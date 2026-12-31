from io import BytesIO
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from docx import Document

from tracker.gemini import AIUnavailableError
from tracker.models import Analysis, Connection, Profile, ProfileDocument


def match_map(*items):
    return {
        idx: {"sources": sources, "reason": reason, "evidence_quote": quote}
        for idx, (sources, reason, quote) in enumerate(items)
    }


class WorkflowTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("person@example.com", password="test-secret-password")
        self.client.force_login(self.user)

    def test_resume_search_review_history_export_delete_and_ownership(self):
        doc = Document()
        doc.add_paragraph("Built production services in Python.")
        buffer = BytesIO()
        doc.save(buffer)
        upload = SimpleUploadedFile("resume.docx", buffer.getvalue())

        profile_url = reverse("profile")
        with patch("tracker.skills.extract_profile_evidence", return_value={"Python": ["Resume"]}):
            self.assertRedirects(self.client.post(profile_url, {"resume_file": upload}), profile_url)

        # Original resume file is stored persistently and downloadable only by owner.
        doc_row = ProfileDocument.objects.get(user=self.user, kind="resume")
        self.assertEqual(doc_row.filename, "resume.docx")
        self.assertContains(self.client.get(profile_url), "resume.docx")
        self.assertContains(self.client.get("/"), "resume.docx")
        dl = self.client.get(reverse("download_document", args=["resume"]))
        self.assertEqual(dl.status_code, 200)
        self.assertEqual(dl["X-Content-Type-Options"], "nosniff")
        self.assertIn("attachment", dl["Content-Disposition"])
        self.assertIn("private", dl["Cache-Control"])
        self.assertEqual(dl.content, buffer.getvalue())

        # URL-only profile edit must NOT trigger another AI extraction.
        with patch("tracker.skills.extract_profile_evidence") as extract:
            self.assertRedirects(self.client.post(profile_url, {
                "github_url": "https://github.com/example",
            }), profile_url)
            extract.assert_not_called()

        for market, host in (("India", "in"), ("Dubai", "ae"), ("Singapore", "sg")):
            self.assertRedirects(self.client.post("/", {
                "action": "search", "role": "sde", "market": market,
            }), "/")
            page = self.client.get("/")
            self.assertContains(page, f"{host}.indeed.com/jobs")
            self.assertContains(page, f"location={market}")

        Connection.objects.create(user=self.user, provider="github", subject="123",
                                  name="example", suggestions={"Kubernetes": ["https://github.com/example/k8s"]})
        job = {"title": "Example role",
               "description": "Required:\nCommercial experience with Python and Kubernetes.\nPreferred:\nPyTorch."}
        extracted = [
            {"skill": "Python", "level": "Required", "quote": "Commercial experience with Python and Kubernetes."},
            {"skill": "Kubernetes", "level": "Required", "quote": "Commercial experience with Python and Kubernetes."},
            {"skill": "PyTorch", "level": "Preferred", "quote": "PyTorch."},
        ]
        with patch("tracker.views.extract_requirements", return_value=extracted):
            self.assertContains(self.client.post("/", {"action": "job", **job}), "Required | Python")

        with patch("tracker.skills.compare_skills", return_value=match_map(
            (["Resume"], "Production Python service listed.", "Built production services in Python."),
            ([], "No Kubernetes evidence found.", ""),
            ([], "No PyTorch evidence found.", ""),
        )):
            response = self.client.post(reverse("analyze"), {
                **job, "requirements": "Required | Python\nRequired | K8s\nPreferred | PyTorch",
            })
        item = Analysis.objects.get()
        self.assertRedirects(response, reverse("analysis", args=[item.pk]))
        detail = self.client.get(response.url)
        self.assertContains(detail, "1 of 2 required skills matched")
        self.assertContains(detail, "Production Python service listed.")
        self.assertContains(detail, "Built production services in Python.")
        self.assertContains(self.client.get("/"), "Example role")

        # Export Markdown
        exported = self.client.get(reverse("export_analysis", args=[item.pk]))
        self.assertEqual(exported.status_code, 200)
        self.assertIn("text/markdown", exported["Content-Type"])
        self.assertIn("1 of 2 (50%)", exported.content.decode("utf-8"))

        # Confirm OAuth GitHub suggestion, verify it hides from pending list, then remove it
        with patch("tracker.skills.extract_profile_evidence", return_value={
            "Python": ["Resume"], "Kubernetes": ["Confirmed profile skill"],
        }):
            self.assertRedirects(self.client.post(reverse("confirm_github_skills"), {
                "source": "oauth", "github_skills": ["Kubernetes"],
            }), profile_url)
            profile_page = self.client.get(profile_url)
            self.assertContains(profile_page, "Confirmed GitHub skills")
            self.assertNotContains(profile_page, "GitHub OAuth suggestions")

        # Rerun AI failure displays notice on analysis page
        with patch("tracker.skills.compare_skills", side_effect=AIUnavailableError("down")):
            failed_rerun = self.client.post(reverse("rerun", args=[item.pk]), follow=True)
            self.assertRedirects(failed_rerun, reverse("analysis", args=[item.pk]))
            self.assertContains(failed_rerun, "AI skill matching is temporarily unavailable")

        with patch("tracker.skills.compare_skills", return_value=match_map(
            (["Resume"], "Matched Python.", ""),
            (["Confirmed profile skill"], "Matched Kubernetes.", ""),
            ([], "Missing PyTorch.", ""),
        )):
            rerun = self.client.post(reverse("rerun", args=[item.pk]))
        self.assertContains(self.client.get(rerun.url), "2 of 2 required skills matched")

        other = User.objects.create_user("other@example.com", password="test-secret-password")
        self.client.force_login(other)
        self.assertEqual(self.client.get(response.url).status_code, 404)
        self.assertEqual(self.client.post(reverse("rerun", args=[item.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("export_analysis", args=[item.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("delete_analysis", args=[item.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("download_document", args=["resume"])).status_code, 404)

        self.client.force_login(self.user)
        # linkedin_pdf download route is disabled (404)
        self.assertEqual(self.client.get(reverse("download_document", args=["linkedin_pdf"])).status_code, 404)
        # Remove confirmed GitHub skill individually
        with patch("tracker.skills.extract_profile_evidence", return_value={"Python": ["Resume"]}):
            self.assertRedirects(self.client.post(reverse("remove_github_skill"), {
                "skill": "Kubernetes",
            }), profile_url)
            self.assertEqual(Profile.objects.get(user=self.user).skills, "")
            # Remove stored resume file (reuses cached digest)
            self.assertRedirects(self.client.post(profile_url, {
                "remove_resume_file": "on",
            }), profile_url)
            self.assertFalse(ProfileDocument.objects.filter(user=self.user, kind="resume").exists())

            # Dedicated remove_resume clears both file and resume text
            self.assertRedirects(self.client.post(reverse("remove_resume")), profile_url)
            self.assertEqual(Profile.objects.get(user=self.user).resume, "")

            self.assertRedirects(self.client.post(reverse("delete_analysis", args=[item.pk])), "/")
            self.assertFalse(Analysis.objects.filter(pk=item.pk).exists())

    def test_invalid_upload_and_empty_requirements(self):
        response = self.client.post(reverse("profile"), {
            "resume_file": SimpleUploadedFile("resume.pdf", b"broken"),
        })
        self.assertContains(response, "Upload an unlocked PDF or DOCX")
        response = self.client.post(reverse("analyze"), {
            "description": "This is a generic description without technical requirements.",
            "requirements": "",
        })
        self.assertContains(response, "Add a requirement or paste a description with more detail.")
        self.assertFalse(Analysis.objects.exists())

    def test_extracted_quotes_survive_review_without_second_model_call(self):
        description = "Required: Experience operating production Terraform deployments."
        job = {"description": description}
        with patch("tracker.views.extract_requirements", return_value=[{
            "skill": "Terraform", "level": "Required", "quote": description,
        }]) as extract, patch("tracker.skills.compare_skills", return_value=match_map(([], "", ""))):
            review = self.client.post("/", {"action": "job", **job})
            self.assertContains(review, "Required | Terraform")
            payload = {
                **job, "requirements": "Required | Terraform",
                "extraction": review.context["extraction"],
            }
            response = self.client.post(reverse("analyze"), payload)
            self.assertContains(self.client.get(response.url), description)
            saved = Analysis.objects.get()
            self.assertEqual(saved.result["rows"][0]["quote"], description)

            payload["description"] += " This description was edited."
            self.client.post(reverse("analyze"), payload)
            edited = Analysis.objects.exclude(pk=saved.pk).get()
            self.assertEqual(edited.result["rows"][0]["quote"], "")
            extract.assert_called_once_with(description)

    def test_ai_unavailability_does_not_fallback_to_regex(self):
        job = {"description": "Required: Python and Kubernetes experience in production."}
        with patch("tracker.views.extract_requirements", side_effect=AIUnavailableError("down")):
            review = self.client.post("/", {"action": "job", **job})
        self.assertContains(review, "AI requirement extraction is temporarily unavailable")
        self.assertEqual(review.context["requirements"], "")
        self.assertNotContains(review, "Required | Kubernetes")

        with patch("tracker.skills.compare_skills", side_effect=AIUnavailableError("down")):
            analyze_resp = self.client.post(reverse("analyze"), {
                **job, "requirements": "Required | Python",
            })
        self.assertEqual(analyze_resp.status_code, 503)
        self.assertContains(analyze_resp, "AI skill matching is temporarily unavailable", status_code=503)
        self.assertFalse(Analysis.objects.exists())

    def test_rate_limit_blocks_excess_extraction_requests(self):
        job = {"description": "Required: Python and Kubernetes experience in production."}
        with patch("tracker.views.extract_requirements", return_value=[]):
            with patch("tracker.views.allow_request", return_value=False):
                resp = self.client.post("/", {"action": "job", **job})
        self.assertEqual(resp.status_code, 429)
        self.assertContains(resp, "Too many AI extraction requests", status_code=429)

    def test_legacy_linkedin_columns_excluded_and_profile_extract_rate_limited(self):
        from tracker.skills import profile_sources

        profile = Profile.objects.create(
            user=User.objects.create_user("legacy@example.com"),
            resume="Python developer",
            linkedin_text="Secret old LinkedIn text",
            linkedin_pdf_text="Secret old LinkedIn PDF",
            skills="Docker",
        )
        sources = profile_sources(profile)
        self.assertEqual(set(sources.keys()), {"Resume", "Confirmed profile skill"})

        doc = Document()
        doc.add_paragraph("Updated Python developer experience.")
        buf = BytesIO()
        doc.save(buf)
        upload = SimpleUploadedFile("new.docx", buf.getvalue())
        self.client.force_login(profile.user)
        with patch("tracker.views.allow_request", return_value=False), patch(
            "tracker.skills.extract_profile_evidence"
        ) as extract:
            resp = self.client.post(reverse("profile"), {"resume_file": upload}, follow=True)
            extract.assert_not_called()
        self.assertContains(resp, "Too many profile AI extraction requests")


class JSearchTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("jobs@example.com")
        self.client.force_login(self.user)
        settings_override = override_settings(
            JSEARCH_API_KEY="server-only-key", GEMINI_API_KEY="", ENABLE_FREE_JOB_FEEDS=False,
        )
        settings_override.enable()
        self.addCleanup(settings_override.disable)

    def search(self, market="Dubai", role="aiml"):
        return self.client.post("/", {"action": "search", "role": role, "market": market})

    def test_search_envelope_markets_and_shared_cache(self):
        from tracker.models import JobSearchCache

        with patch("tracker.jobs.requests.get") as get:
            get.return_value.status_code = 200
            get.return_value.json.return_value = {"data": {"jobs": [
                {"job_id": "example", "job_title": "Example engineer", "employer_name": "Example",
                 "job_description": "Required: Python experience in a production environment."},
            ], "cursor": "unused"}}
            for market, code in (("India", "in"), ("Dubai", "ae"), ("Singapore", "sg")):
                self.assertRedirects(self.search(market), "/")
                self.assertEqual(get.call_args.kwargs["params"]["country"], code)
                self.assertEqual(get.call_args.kwargs["params"]["num_pages"], 1)
                self.assertIn(market, get.call_args.kwargs["params"]["query"])
            self.assertEqual(JobSearchCache.objects.count(), 3)
            self.assertRedirects(self.search("India", "sde"), "/")
            self.assertIn("Software Development Engineer", get.call_args.kwargs["params"]["query"])

            # Direct combobox text values also resolve preset labels and custom roles/locations
            self.assertRedirects(self.client.post("/", {
                "action": "search",
                "role": "Rust Systems Engineer",
                "market": "Toronto",
            }), "/")
            self.assertEqual(get.call_args.kwargs["params"]["query"], "Rust Systems Engineer jobs in Toronto")
            self.assertNotIn("country", get.call_args.kwargs["params"])
            page_custom = self.client.get("/")
            self.assertContains(page_custom, "Rust+Systems+Engineer")
            self.assertContains(page_custom, "location=Toronto")

            # Stage 1 broad search + Stage 2 full-resume AI re-ranking when toggle is ON
            Profile.objects.filter(user=self.user).update(
                resume="Built FastAPI and Pinecone RAG microservices in Python.",
                ai_evidence={"Python": ["Resume"], "FastAPI": ["Resume"]},
            )
            get.return_value.json.return_value = {"data": {"jobs": [
                {"job_id": "j1", "job_title": "Java Legacy Dev", "employer_name": "OldCo",
                 "job_description": "Required: Java Spring Boot experience."},
                {"job_id": "j2", "job_title": "LLM Backend Engineer", "employer_name": "AICo",
                 "job_description": "Required: Python FastAPI and RAG pipeline experience."},
            ]}}
            from hashlib import sha256
            j1_key = sha256(b"j1").hexdigest()
            j2_key = sha256(b"j2").hexdigest()
            with patch("tracker.jobs.rank_jobs_with_resume", return_value={
                j1_key: {"score": 25, "reason": "Java mismatch."},
                j2_key: {"score": 92, "reason": "Strong fit: FastAPI + RAG project matches."},
            }) as rank_mock:
                self.assertRedirects(self.client.post("/", {
                    "action": "search",
                    "role": "backend",
                    "market": "India",
                    "use_resume": "on",
                }), "/")
                # Stage 1 query stays broad (no keyword stuffing)
                self.assertEqual(get.call_args.kwargs["params"]["query"], "Backend Engineer jobs in India")
                ranked_page = self.client.get("/")
                self.assertContains(ranked_page, "92% resume fit")
                self.assertContains(ranked_page, "Strong fit: FastAPI + RAG project matches.")
                self.assertLess(
                    ranked_page.content.index(b"LLM Backend Engineer"),
                    ranked_page.content.index(b"Java Legacy Dev"),
                )
                # Cached by digest — second GET does not re-call Gemini
                self.client.get("/")
                rank_mock.assert_called_once()

            # Experience level, employment type, salary, and visa sponsorship metadata
            get.return_value.json.return_value = {"data": {"jobs": [
                {
                    "job_id": "meta-1",
                    "job_title": "Senior Backend Contractor",
                    "employer_name": "CloudCorp",
                    "job_description": "We offer visa sponsorship for qualified candidates.",
                    "job_employment_type": "CONTRACTOR",
                    "job_is_remote": True,
                    "job_min_salary": 120000,
                    "job_max_salary": 150000,
                    "job_salary_currency": "USD",
                    "job_salary_period": "YEAR",
                    "job_required_experience": {"required_experience_in_months": 60},
                },
            ]}}
            visa_key = sha256(b"meta-1").hexdigest()
            with patch("tracker.jobs.classify_jobs_visa", return_value={visa_key: "Visa sponsorship"}), \
                    patch("tracker.jobs.classify_jobs_experience", return_value={}):
                self.assertRedirects(self.client.post("/", {
                    "action": "search",
                    "role": "backend",
                    "market": "United States",
                    "experience_level": "senior",
                    "employment_type": "CONTRACTOR",
                }), "/")
                self.assertEqual(get.call_args.kwargs["params"]["query"], "senior Backend Engineer jobs in United States")
                self.assertEqual(get.call_args.kwargs["params"]["employment_types"], "CONTRACTOR")
                meta_page = self.client.get("/")
                self.assertContains(meta_page, "Contract")
                self.assertContains(meta_page, "Remote")
                self.assertContains(meta_page, "5+ yrs exp")
                self.assertContains(meta_page, "$120,000–150,000 / year")
                self.assertContains(meta_page, "Visa sponsorship")

            # Re-running Search jobs fetches fresh results and falls back to AI experience classification
            calls_before_refresh = get.call_count
            get.return_value.json.return_value = {"data": {"jobs": [
                {
                    "job_id": "meta-2",
                    "job_title": "Backend Engineer",
                    "employer_name": "FreshCorp",
                    "job_description": "Requires 3+ years of Python backend experience.",
                },
            ]}}
            exp_key = sha256(b"meta-2").hexdigest()
            with patch("tracker.jobs.classify_jobs_visa", return_value={}), \
                    patch("tracker.jobs.classify_jobs_experience", return_value={exp_key: "2–5 yrs exp"}):
                self.assertRedirects(self.client.post("/", {
                    "action": "search",
                    "role": "backend",
                    "market": "United States",
                    "experience_level": "senior",
                    "employment_type": "CONTRACTOR",
                }), "/")
                self.assertEqual(get.call_count, calls_before_refresh + 1)
                refreshed_page = self.client.get("/")
                self.assertContains(refreshed_page, "FreshCorp")
                self.assertContains(refreshed_page, "2–5 yrs exp")

            self.client.force_login(User.objects.create_user("another-jobs@example.com"))
            with patch("tracker.jobs.classify_jobs_visa", return_value={}), \
                    patch("tracker.jobs.classify_jobs_experience", return_value={}):
                self.assertRedirects(self.search("Singapore"), "/")
            self.assertEqual(get.call_count, 9)
            page = self.client.get("/")
            self.assertContains(page, "FreshCorp")
            self.assertNotContains(page, "server-only-key")

    def test_quota_retains_cached_listings_and_limits_retries(self):
        from datetime import timedelta
        from django.utils import timezone
        from tracker.models import JobSearchCache

        JobSearchCache.objects.create(role="aiml", market="Dubai",
                                      fetched_at=timezone.now() - timedelta(days=2),
                                      jobs=[{"key": "old", "title": "Cached engineer", "description": ""}])
        with patch("tracker.jobs.requests.get") as get:
            get.return_value.status_code = 429
            self.assertRedirects(self.search(), "/")
            self.assertRedirects(self.search(), "/")
            get.assert_called_once()
        page = self.client.get("/")
        self.assertContains(page, "Cached engineer")
        self.assertContains(page, "quota")
        self.assertContains(page, "Search LinkedIn")

    def test_job_detail_and_rank_after_skill_analysis(self):
        from hashlib import sha256
        from django.utils import timezone
        from tracker.models import JobSearchCache

        Profile.objects.create(user=self.user, resume="Built software with Python")
        jobs = []
        for title, skill in (("Lower match", "Docker"), ("Higher match", "Python"), ("No description", "")):
            jobs.append({"key": sha256(title.encode()).hexdigest(), "title": title,
                         "description": f"Required:\nProfessional production experience with {skill}." if skill else "",
                         "company": "Example", "url": "", "location": "India", "publisher": "Example"})
        cache_obj = JobSearchCache.objects.create(role="aiml", market="India", jobs=jobs, fetched_at=timezone.now())
        for listing, skill, matched_sources in (
            (jobs[0], "Docker", []),
            (jobs[1], "Python", ["Resume"]),
        ):
            path = reverse("job_detail", args=[cache_obj.pk, listing["key"]])
            self.assertContains(self.client.get(path), "Find Skill Gaps")
            with patch("tracker.views.extract_requirements", return_value=[{
                "skill": skill, "level": "Required", "quote": listing["description"],
            }]):
                review = self.client.post(path)
            with patch("tracker.skills.compare_skills", return_value=match_map((matched_sources, "", ""))):
                response = self.client.post(reverse("analyze"), {
                    "description": listing["description"].replace("\n", "\r\n"),
                    "requirements": f"Required | {skill}", "extraction": review.context["extraction"],
                })
            self.assertEqual(response.status_code, 302)
        with patch("tracker.skills.extract_profile_evidence", return_value={"Python": ["Resume"]}):
            page = self.client.get("/")
        self.assertContains(page, "100% required-skill match")
        self.assertContains(page, "0% required-skill match")
        self.assertLess(page.content.index(b"Higher match"), page.content.index(b"Lower match"))
        missing = reverse("job_detail", args=[cache_obj.pk, jobs[-1]["key"]])
        self.assertContains(self.client.get(missing), "too little description")
        self.assertNotContains(self.client.get(missing), "Find Skill Gaps")
        other = User.objects.create_user("private-jobs@example.com")
        self.client.force_login(other)
        self.assertNotContains(self.client.get("/"), "100% required-skill match")

    def test_api_failure_leaves_manual_search_available(self):
        from requests import Timeout

        with patch("tracker.jobs.requests.get", side_effect=Timeout) as get:
            self.assertRedirects(self.search(), "/")
            self.assertRedirects(self.search(), "/")
            get.assert_called_once()
        page = self.client.get("/")
        self.assertContains(page, "Job search is temporarily unavailable")
        self.assertContains(page, "Search Indeed")
        self.assertContains(page, "Analyze a job")


class ProfileLinkTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_links_and_confirmed_public_github_skills(self):
        from tracker.skills import evidence

        user = User.objects.create_user("links@example.com")
        self.client.force_login(user)
        profile_url = reverse("profile")
        self.assertRedirects(self.client.post(profile_url, {
            "github_url": "https://github.com/example",
            "linkedin_url": "https://www.linkedin.com/in/example",
        }), profile_url)
        page = self.client.get(profile_url)
        self.assertContains(page, 'href="https://www.linkedin.com/in/example"')
        self.assertContains(self.client.get("/"), 'href="https://www.linkedin.com/jobs/search/?')
        with patch("tracker.views.github_evidence", return_value={"Python": []}) as lookup:
            self.assertRedirects(self.client.post(reverse("import_github")), profile_url)
            lookup.assert_called_once_with("example")
        self.assertNotIn("Python", evidence(Profile.objects.get(user=user)))
        with patch("tracker.skills.extract_profile_evidence", return_value={
            "Python": ["Confirmed profile skill"],
        }) as extract:
            self.assertRedirects(self.client.post(reverse("confirm_github_skills"), {
                "github_skills": ["Python", "Docker"],
            }), profile_url)
            self.assertEqual(evidence(Profile.objects.get(user=user)),
                             {"Python": ["Confirmed profile skill"]})
            # Cached by digest — second call does not hit AI again.
            self.assertEqual(evidence(Profile.objects.get(user=user)),
                             {"Python": ["Confirmed profile skill"]})
            extract.assert_called_once()


class JobURLTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_public_posting_enters_existing_review(self):
        self.client.force_login(User.objects.create_user("url@example.com"))
        html = '''<script type="application/ld+json">{
            "@graph": [{"@type": "JobPosting", "title": "Python Engineer",
            "description": "<p>Required: Python experience building production services.</p>"}]
        }</script>'''
        with patch("tracker.job_urls.read_public_page", return_value=html), patch(
            "tracker.views.extract_requirements",
            return_value=[{"skill": "Python", "level": "Required", "quote": "Python experience"}],
        ):
            page = self.client.post("/", {"action": "job_url", "url": "https://example.org/jobs/1"})
        self.assertContains(page, "Required | Python")
        self.assertEqual(page.context["job"].cleaned_data["title"], "Python Engineer")

    def test_private_destination_offers_manual_entry_without_connecting(self):
        import socket

        self.client.force_login(User.objects.create_user("private-url@example.com"))
        with patch("tracker.job_urls.socket.getaddrinfo", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443)),
        ]), patch("tracker.job_urls.socket.create_connection") as connect:
            page = self.client.post("/", {"action": "job_url", "url": "https://example.org/jobs/1"})
        connect.assert_not_called()
        self.assertContains(page, "Could not read the posting")
        self.assertContains(page, "Paste a job description instead")

    def test_linkedin_job_id_matches_cached_alternate_link(self):
        from django.utils import timezone
        from tracker.models import JobSearchCache

        self.client.force_login(User.objects.create_user("linkedin-job@example.com"))
        JobSearchCache.objects.create(role="aiml", market="India", fetched_at=timezone.now(), jobs=[{
            "key": "cached-key", "title": "Engineer", "company": "Example",
            "url": "https://example.org/careers/1",
            "alternate_urls": ["https://in.linkedin.com/jobs/view/python-engineer-4491282968?tracking=1"],
            "description": "Required: Python for developing and operating production services.",
        }])
        with patch("tracker.views.extract_requirements", return_value=[{
            "skill": "Python", "level": "Required", "quote": "Python for developing",
        }]):
            page = self.client.post("/", {
                "action": "job_url", "url": "https://www.linkedin.com/jobs/view/4491282968/",
            })
        self.assertContains(page, "Required | Python")

    def test_uncached_linkedin_url_uses_configured_job_details_provider(self):
        self.client.force_login(User.objects.create_user("live-linkedin-job@example.com"))
        with override_settings(JSEARCH_API_KEY="server-test-key"), patch(
            "tracker.job_urls.requests.get"
        ) as get, patch("tracker.views.extract_requirements", return_value=[{
            "skill": "Python", "level": "Required", "quote": "Python experience",
        }]):
            get.return_value.json.return_value = {"data": [{
                "job_uid": "4491282968", "job_title": "Engineer", "employer_name": "Example",
                "job_description": "Required: Python experience building and maintaining services.",
            }]}
            page = self.client.post("/", {
                "action": "job_url", "url": "https://www.linkedin.com/jobs/view/4491282968/",
            })
            self.assertEqual(get.call_args.kwargs["params"], {"job_id": "4491282968"})
        self.assertContains(page, "Required | Python")
        self.assertNotContains(page, "server-test-key")


class GeminiAITests(TestCase):
    def test_transient_errors_advance_to_next_model_and_no_regex_fallback(self):
        from google.genai.errors import ClientError, ServerError
        from tracker.gemini import extract_requirements

        description = "Required: Terraform experience."
        with override_settings(GEMINI_API_KEY=""):
            with self.assertRaises(AIUnavailableError):
                extract_requirements(description)

        with override_settings(
            GEMINI_API_KEY="test", GEMINI_MODEL="primary", GEMINI_FALLBACK_MODELS=("secondary",)
        ), patch("tracker.gemini.genai.Client") as client, self.assertLogs("tracker.gemini"):
            generate = client.return_value.__enter__.return_value.models.generate_content
            generate.side_effect = [
                ClientError(429, {"error": {"message": "Quota exceeded"}}),
                SimpleNamespace(
                    text='{"requirements":[{"skill":"Terraform","level":"Required",'
                         '"quote":"Required: Terraform experience."}]}',
                    usage_metadata=SimpleNamespace(prompt_token_count=20, candidates_token_count=10, total_token_count=30),
                ),
            ]
            self.assertEqual(extract_requirements(description)[0]["skill"], "Terraform")
            self.assertEqual([call.kwargs["model"] for call in generate.call_args_list],
                             ["primary", "secondary"])
            config = generate.call_args.kwargs["config"]
            self.assertIn("requirements", config.response_json_schema["properties"])
            self.assertIsNone(config.response_schema)

            generate.reset_mock()
            generate.side_effect = [
                ServerError(503, {"error": {"status": "UNAVAILABLE", "message": "Overloaded"}}),
                SimpleNamespace(
                    text='{"requirements":[{"skill":"Terraform","level":"Required",'
                         '"quote":"Required: Terraform experience."}]}',
                ),
            ]
            self.assertEqual(extract_requirements(description)[0]["skill"], "Terraform")
            self.assertEqual([call.kwargs["model"] for call in generate.call_args_list],
                             ["primary", "secondary"])

            generate.reset_mock()
            generate.side_effect = ClientError(400, {"error": {"message": "Invalid request"}})
            with self.assertRaises(AIUnavailableError):
                extract_requirements("Required: Python.")
            generate.assert_called_once()

            generate.reset_mock()
            generate.side_effect = ClientError(429, {"error": {"message": "Quota exceeded"}})
            with self.assertRaises(AIUnavailableError):
                extract_requirements("Required: Python.")
            self.assertEqual(generate.call_count, 2)

    def test_profile_evidence_matching_quotes_and_github_grounding(self):
        from tracker.gemini import compare_skills, extract_github_skills, extract_profile_evidence

        with override_settings(GEMINI_API_KEY="test", GEMINI_MODEL="primary", GEMINI_FALLBACK_MODELS=()), \
                patch("tracker.gemini.genai.Client") as client:
            generate = client.return_value.__enter__.return_value.models.generate_content
            generate.return_value = SimpleNamespace(
                text='{"skills":[{"skill":"Kubernetes","sources":["Resume","LinkedIn PDF"]}]}'
            )
            result = extract_profile_evidence({"Resume": "Operated K8s clusters", "LinkedIn PDF": ""})
            self.assertEqual(result, {"Kubernetes": ["Resume"]})

            generate.return_value = SimpleNamespace(
                text='{"matches":[{"index":0,"sources":["Resume","LinkedIn experience"],'
                     '"reason":"Equivalent to Kubernetes.","evidence_quote":"Deployed Kubernetes"},'
                     '{"index":1,"sources":["LinkedIn PDF"],'
                     '"reason":"Not found.","evidence_quote":"Fake quote"}]}'
            )
            matched = compare_skills(
                [{"skill": "K8s", "level": "Required"}, {"skill": "Go", "level": "Required"}],
                {"Resume": "Deployed Kubernetes", "LinkedIn PDF": ""},
            )
            self.assertEqual(matched[0]["sources"], ["Resume"])
            self.assertEqual(matched[0]["evidence_quote"], "Deployed Kubernetes")
            self.assertEqual(matched[1]["sources"], [])
            self.assertEqual(matched[1]["evidence_quote"], "")

            generate.return_value = SimpleNamespace(
                text='{"skills":[{"skill":"PyTorch","repo_urls":'
                     '["https://github.com/a/b","https://evil.example/fake"]}]}'
            )
            gh = extract_github_skills([{
                "url": "https://github.com/a/b", "name": "b",
                "language": "Python", "description": "Deep learning", "readme": "Uses PyTorch",
            }])
            self.assertEqual(gh, {"PyTorch": ["https://github.com/a/b"]})

    def test_rank_jobs_uses_decision_models_with_generative_fallback(self):
        from tracker.gemini import rank_jobs_with_resume

        jobs = [
            {"key": "job-a", "title": "Python Engineer", "company": "Acme", "description": "Python Django"},
            {"key": "job-b", "title": "Rust Engineer", "company": "Beta", "description": "Rust systems"},
        ]
        sources = {"Resume": "Built Django APIs in Python."}

        with override_settings(
            GEMINI_API_KEY="test",
            GEMINI_DECISION_MODELS=("gemini-decision-2", "gemini-decision-1"),
            GEMINI_MODEL="primary",
            GEMINI_FALLBACK_MODELS=(),
        ), patch("tracker.gemini.httpx.Client") as http_client, self.assertLogs("tracker.gemini"):
            post = http_client.return_value.__enter__.return_value.post
            post.side_effect = [
                SimpleNamespace(
                    status_code=503,
                    text="Unavailable",
                    json=lambda: {"error": {"message": "Overloaded"}},
                ),
                SimpleNamespace(
                    status_code=200,
                    json=lambda: {
                        "answers": {
                            "job_0": {"score": 3.4, "confidence": 0.82},
                            "job_1": {"score": 0.8, "confidence": 0.91},
                        },
                        "usage": {"total_input_tokens": 120, "total_output_tokens": 0, "total_tokens": 120},
                    },
                ),
            ]
            ranked = rank_jobs_with_resume(jobs, sources)
            self.assertEqual([c.kwargs["json"]["model"] for c in post.call_args_list],
                             ["gemini-decision-2", "gemini-decision-1"])
            self.assertEqual(ranked["job-a"]["score"], 85)
            self.assertIn("Strong fit", ranked["job-a"]["reason"])
            self.assertEqual(ranked["job-b"]["score"], 20)

        with override_settings(
            GEMINI_API_KEY="test",
            GEMINI_DECISION_MODELS=("gemini-decision-2",),
            GEMINI_MODEL="primary",
            GEMINI_FALLBACK_MODELS=(),
        ), patch("tracker.gemini.httpx.Client") as http_client, patch("tracker.gemini.genai.Client") as gen_client:
            http_client.return_value.__enter__.return_value.post.return_value = SimpleNamespace(
                status_code=503, text="Unavailable", json=lambda: {"error": {"message": "Down"}},
            )
            gen_client.return_value.__enter__.return_value.models.generate_content.return_value = SimpleNamespace(
                text='{"fits":[{"key":"job-a","score":88,"reason":"Fallback generative match."}]}'
            )
            ranked = rank_jobs_with_resume(jobs, sources)
            self.assertEqual(ranked["job-a"], {"score": 88, "reason": "Fallback generative match."})


@override_settings(RAG_API_BASE_URL="")
class HelpChatTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_nvidia_chat_multi_turn_sanitization_and_rate_limit(self):
        url = reverse("help_chat")
        self.assertEqual(self.client.post(url, {"question": "Where do I start?"}).status_code, 302)
        self.client.force_login(User.objects.create_user("help@example.com"))
        history = json.dumps([
            {"role": "system", "content": "ignored override"},
            {"role": "user", "content": "How do I upload?"},
            {"role": "assistant", "content": "Use Your profile."},
        ])
        with override_settings(NVIDIA_API_KEY="server-test-key"), patch("tracker.help_chat.requests.post") as send:
            send.return_value.json.return_value = {
                "choices": [{"message": {"content": "Click Save profile after uploading."}}],
            }
            result = self.client.post(url, {"question": "Then what?", "history": history})
            self.assertEqual(result.json(), {"answer": "Click Save profile after uploading.", "source": "nvidia"})
            messages = send.call_args.kwargs["json"]["messages"]
            self.assertEqual(messages[0]["role"], "system")
            self.assertEqual(messages[1], {"role": "user", "content": "How do I upload?"})
            self.assertEqual(messages[2], {"role": "assistant", "content": "Use Your profile."})
            self.assertEqual(messages[3], {"role": "user", "content": "Then what?"})
            self.assertNotIn("ignored override", str(messages))
            self.assertNotIn("help@example.com", str(messages))
            self.assertNotContains(result, "server-test-key")
        with override_settings(NVIDIA_API_KEY=""):
            self.assertEqual(self.client.post(url, {"question": "Where do I start?"}).status_code, 503)
        with patch("tracker.views.allow_request", return_value=False):
            self.assertEqual(self.client.post(url, {"question": "Where do I start?"}).status_code, 429)


class LinkedInOAuthTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("li-oauth@example.com")
        self.client.force_login(self.user)

    def test_linkedin_callback_skips_nonce_requirement_and_validates_state(self):
        from unittest.mock import MagicMock

        mock_client = MagicMock()
        mock_client.framework.get_state_data.return_value = {"redirect_uri": "http://localhost:8000/connect/linkedin/callback/", "nonce": "sent-nonce"}
        mock_client._format_state_params.return_value = {"code": "abc", "state": "valid-state"}
        mock_client.fetch_access_token.return_value = {"id_token": "jwt", "access_token": "tok"}
        mock_client.parse_id_token.return_value = {"sub": "li-user-1", "name": "Jane Doe"}

        with patch("tracker.views.provider_client", return_value=mock_client):
            resp = self.client.get(reverse("callback", args=["linkedin"]), {"code": "abc", "state": "valid-state"})
        self.assertRedirects(resp, reverse("profile"))
        mock_client.parse_id_token.assert_called_once_with(
            {"id_token": "jwt", "access_token": "tok", "userinfo": {"sub": "li-user-1", "name": "Jane Doe"}},
            nonce=None,
            leeway=120,
        )
        conn = Connection.objects.get(user=self.user, provider="linkedin")
        self.assertEqual(conn.subject, "li-user-1")
        self.assertEqual(conn.name, "Jane Doe")

        # Invalid state must fail safely without saving another connection.
        mock_client.framework.get_state_data.return_value = None
        with patch("tracker.views.provider_client", return_value=mock_client), self.assertLogs("tracker.views", level="WARNING"):
            resp = self.client.get(reverse("callback", args=["linkedin"]), {"code": "abc", "state": "bad"})
        self.assertRedirects(resp, reverse("profile"))
        self.assertEqual(Connection.objects.filter(user=self.user, provider="linkedin").count(), 1)


class RAGIntegrationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("rag@example.com")
        self.client.force_login(self.user)
        self.profile = Profile.objects.create(user=self.user, resume="Python backend engineer.")

    def test_sync_retrieve_sse_chat_and_fallback(self):
        from tracker import rag
        from tracker.skills import compare

        with override_settings(
            RAG_API_BASE_URL="https://rag.example.com",
            RAG_API_KEY="rag-secret",
            NVIDIA_API_KEY="nvidia-secret",
        ):
            # Sync resume replaces previous doc_id and sends X-API-Key
            self.profile.rag_resume_doc_id = "old-doc"
            self.profile.save(update_fields=["rag_resume_doc_id"])
            with patch("tracker.rag.requests.post") as post, patch("tracker.rag.requests.delete") as delete:
                post.return_value.json.return_value = {"doc_id": "new-doc"}
                delete.return_value.status_code = 200
                doc_id = rag.sync_resume(
                    self.profile,
                    upload_info={
                        "filename": "cv.pdf", "data": b"%PDF-fake", "content_type": "application/pdf",
                    },
                )
                self.assertEqual(doc_id, "new-doc")
                self.assertTrue(self.profile.rag_user_id.startswith("st_"))
                self.assertEqual(post.call_args.kwargs["headers"], {"X-API-Key": "rag-secret"})
                self.assertIn("/ingest/file", post.call_args.args[0])
                delete.assert_called_once()
                self.assertIn("old-doc", delete.call_args.args[0])

            # Retrieve enriches compare() sources with unique chunk beyond base resume
            with patch("tracker.rag.requests.post") as post, patch(
                "tracker.skills.compare_skills", return_value=match_map((["Resume"], "Matched.", "PyTorch"))
            ) as mock_compare:
                post.return_value.status_code = 200
                post.return_value.json.return_value = {
                    "chunks": [{"text": "Deep experience training PyTorch transformers."}]
                }
                compare([{"skill": "PyTorch", "level": "Required"}], self.profile)
                sent_resume = mock_compare.call_args.args[1]["Resume"]
                self.assertIn("PyTorch transformers", sent_resume)

            # SSE chat stream assembly + clear endpoint
            with patch("tracker.rag.requests.post") as post:
                session_resp = SimpleNamespace(
                    raise_for_status=lambda: None,
                    json=lambda: {"session_id": f"{self.profile.rag_user_id}_s1"},
                )
                sse_lines = [
                    'data: {"token": "Hello "}',
                    'data: {"token": "from RAG."}',
                    'data: {"done": true}',
                ]

                class FakeStreamResp:
                    def raise_for_status(self): pass
                    def iter_lines(self, decode_unicode=True): return iter(sse_lines)
                    def __enter__(self): return self
                    def __exit__(self, *args): return False

                post.side_effect = [session_resp, FakeStreamResp()]
                resp = self.client.post(reverse("help_chat"), {"question": "What is in my resume?"})
                self.assertEqual(resp.json(), {"answer": "Hello from RAG.", "source": "rag"})

                post.side_effect = None
                post.return_value.status_code = 200
                clear_resp = self.client.post(reverse("help_chat_clear"))
                self.assertEqual(clear_resp.json(), {"cleared": True})
                self.assertIn("/history/clear", post.call_args.args[0])

            # Toggle off resume context: skips RAG completely and calls NVIDIA directly
            with patch("tracker.rag.ask_rag_chat") as rag_chat, patch(
                "tracker.views.answer_question", return_value="General help only."
            ):
                resp = self.client.post(reverse("help_chat"), {
                    "question": "How do I search?", "use_resume": "0",
                })
                rag_chat.assert_not_called()
                self.assertEqual(resp.json(), {"answer": "General help only.", "source": "nvidia"})

            # Graceful fallback to NVIDIA when RAG stream errors
            with patch("tracker.rag.ask_rag_chat", return_value=None), patch(
                "tracker.views.answer_question", return_value="Fallback reply."
            ):
                resp = self.client.post(reverse("help_chat"), {"question": "How do I search?"})
                self.assertEqual(resp.json(), {"answer": "Fallback reply.", "source": "nvidia"})


class FreeJobFeedsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("freefeeds@example.com")
        self.client.force_login(self.user)
        settings_override = override_settings(
            JSEARCH_API_KEY="",
            GEMINI_API_KEY="",
            ENABLE_FREE_JOB_FEEDS=True,
            ATS_GREENHOUSE_BOARDS=("anthropic",),
            ATS_LEVER_SITES=("mistral",),
            ATS_ASHBY_BOARDS=("openai",),
        )
        settings_override.enable()
        self.addCleanup(settings_override.disable)

    def _mock_response(self, payload):
        class Resp:
            status_code = 200

            def raise_for_status(self):
                return None

            def json(self):
                return payload

        return Resp()

    def test_search_without_jsearch_key_aggregates_free_feeds_and_ats(self):
        def fake_get(url, **kwargs):
            if "jobseveryhour.com" in url:
                return self._mock_response({"jobs": [{
                    "id": "jeh-1", "title": "AI/ML Engineer", "company": "GlobalAI",
                    "location": "Bengaluru, India", "description": "<p>Build ML systems in Python.</p>",
                    "url": "https://jobseveryhour.com/jobs/jeh-1", "employment_type": "Full-time",
                }]})
            if "jobicy.com" in url:
                return self._mock_response({"jobs": [{
                    "id": "jobicy-1", "jobTitle": "Remote ML Engineer", "companyName": "RemoteCo",
                    "jobGeo": "Anywhere", "jobDescription": "<p>LLM pipelines</p>",
                    "url": "https://jobicy.com/jobs/1", "annualSalaryMin": 120000, "annualSalaryMax": 150000,
                }]})
            if "boards-api.greenhouse.io" in url:
                return self._mock_response({"jobs": [{
                    "id": 99, "title": "Applied AI Engineer", "location": {"name": "Remote - India"},
                    "content": "&lt;p&gt;Safety and ML&lt;/p&gt;",
                    "absolute_url": "https://boards.greenhouse.io/anthropic/jobs/99",
                }]})
            if "api.lever.co" in url:
                return self._mock_response([{
                    "id": "lev-1", "text": "ML Inference Engineer",
                    "categories": {"location": "India", "commitment": "Full-time"},
                    "descriptionPlain": "Optimize GPU inference.",
                    "hostedUrl": "https://jobs.lever.co/mistral/lev-1",
                }])
            if "api.ashbyhq.com" in url:
                return self._mock_response({"jobs": [{
                    "id": "ash-1", "title": "Research Engineer, AI/ML", "location": "Bengaluru, India",
                    "descriptionPlain": "Train frontier models.",
                    "jobUrl": "https://jobs.ashbyhq.com/openai/ash-1",
                    "employmentType": "FullTime",
                }]})
            if "devglobaljobs.com" in url:
                return self._mock_response({"jobs": [{
                    "id": "dgj-1", "title": "AI/ML Engineer", "company": "GlobalDevCo",
                    "city": "Bengaluru", "country": "India", "description": "<p>MLOps &amp; Python</p>",
                    "url": "https://devglobaljobs.com/jobs/dgj-1", "employment_type": "Full-time",
                }]})
            if "remotive.com" in url:
                return self._mock_response({"jobs": [{
                    "id": "rem-1", "title": "AI/ML Engineer", "company_name": "RemotiveAI",
                    "candidate_required_location": "Worldwide", "description": "<p>PyTorch</p>",
                    "url": "https://remotive.com/remote-jobs/rem-1", "job_type": "full_time",
                }]})
            raise AssertionError(f"Unexpected GET {url}")

        def fake_post(url, **kwargs):
            if "youth4work.com" in url:
                return self._mock_response({"jobs": [{
                    "id": "y4w-1", "title": "Junior AI/ML Developer", "company": "TechIndia",
                    "city": "Coimbatore", "description": "Python and scikit-learn.",
                    "url": "https://www.youth4work.com/jobs/y4w-1",
                }]})
            raise AssertionError(f"Unexpected POST {url}")

        with patch("tracker.job_feeds.requests.get", side_effect=fake_get), \
                patch("tracker.job_feeds.requests.post", side_effect=fake_post):
            resp = self.client.post("/", {"action": "search", "role": "aiml", "market": "India"})
            self.assertRedirects(resp, "/")

        page = self.client.get("/")
        self.assertContains(page, "GlobalAI")
        self.assertContains(page, "Jobs Every Hour")
        self.assertContains(page, "TechIndia")
        self.assertContains(page, "Youth4work")
        self.assertContains(page, "Greenhouse")
        self.assertContains(page, "Lever")
        self.assertContains(page, "Ashby")
        self.assertContains(page, "Dev Global Jobs")
        self.assertContains(page, "Remotive")
        self.assertNotContains(page, "In-app job search is unavailable")

    def test_remote_and_germany_feeds_and_jsearch_quota_fallback(self):
        def fake_get(url, **kwargs):
            if "jobseveryhour.com" in url:
                return self._mock_response({"jobs": []})
            if "arbeitnow.com" in url:
                return self._mock_response({"data": [{
                    "slug": "arb-1", "title": "Backend Python Engineer", "company_name": "BerlinTech",
                    "location": "Berlin, Germany", "description": "<p>FastAPI &amp; Postgres</p>",
                    "url": "https://www.arbeitnow.com/view/arb-1", "remote": True,
                    "visa_sponsorship": True, "job_types": ["Full-time"],
                }]})
            if "himalayas.app" in url:
                return self._mock_response({"jobs": [{
                    "guid": "him-1", "title": "Backend Engineer", "companyName": "CloudOrg",
                    "locationRestrictions": ["Worldwide"], "description": "Python services",
                    "applicationLink": "https://himalayas.app/jobs/him-1",
                }]})
            if "remoteok.com" in url:
                return self._mock_response([
                    {"legal": "Remote OK"},
                    {"id": "rok-1", "position": "Backend Systems Engineer", "company": "DistCo",
                     "location": "Remote", "description": "Distributed Python",
                     "url": "https://remoteok.com/l/rok-1"},
                ])
            return self._mock_response({"jobs": []})

        with override_settings(JSEARCH_API_KEY="server-only-key"), \
                patch("tracker.jobs.requests.get") as jsearch_get, \
                patch("tracker.job_feeds.requests.get", side_effect=fake_get):
            jsearch_get.return_value.status_code = 429
            self.assertRedirects(
                self.client.post("/", {"action": "search", "role": "backend", "market": "Germany"}),
                "/",
            )
            jsearch_get.assert_not_called()
            page = self.client.get("/")
            self.assertContains(page, "BerlinTech")
            self.assertContains(page, "Arbeitnow")
            self.assertContains(page, "Visa sponsorship")

            cache.clear()
            self.assertRedirects(
                self.client.post("/", {"action": "search", "role": "backend", "market": "Remote"}),
                "/",
            )
            remote_page = self.client.get("/")
            self.assertContains(remote_page, "CloudOrg")
            self.assertContains(remote_page, "DistCo")

    def test_title_and_experience_filtering_rejects_irrelevant_roles(self):
        def fake_get(url, **kwargs):
            if "boards-api.greenhouse.io" in url:
                return self._mock_response({"jobs": [
                    {"id": 1, "title": "HR Generalist", "location": {"name": "Dubai, UAE"},
                     "content": "Scale AI is an AI data company.", "absolute_url": "https://boards.greenhouse.io/scaleai/jobs/1"},
                    {"id": 2, "title": "Product Manager of AI Applications", "location": {"name": "Dubai, UAE"},
                     "content": "Lead AI product roadmap.", "absolute_url": "https://boards.greenhouse.io/scaleai/jobs/2"},
                    {"id": 3, "title": "Head of Solutions Engineering, EMEA", "location": {"name": "Dubai, UAE"},
                     "content": "Lead solutions engineering for AI.", "absolute_url": "https://boards.greenhouse.io/scaleai/jobs/3"},
                ]})
            if "jobicy.com" in url:
                return self._mock_response({"jobs": [
                    {"id": "j-1", "jobTitle": "Software Engineer II, Risk Engineering", "companyName": "Flex",
                     "jobGeo": "Anywhere", "jobDescription": "Maintain financial systems.",
                     "url": "https://jobicy.com/jobs/j-1"},
                ]})
            return self._mock_response({"jobs": []})

        with override_settings(JSEARCH_API_KEY="server-only-key"), \
                patch("tracker.job_feeds.requests.get", side_effect=fake_get), \
                patch("tracker.jobs.fetch_jobs", return_value=[{
                    "key": "dubai-ai-1", "title": "Junior AI/ML Engineer", "company": "DubaiAI",
                    "location": "Dubai, UAE", "description": "Build PyTorch models.",
                    "url": "https://example.com/1", "alternate_urls": [], "publisher": "Example",
                }]) as jsearch_fetch:
            self.assertRedirects(
                self.client.post("/", {
                    "action": "search",
                    "role": "AI/ML Engineer",
                    "market": "Dubai",
                    "experience_level": "entry",
                }),
                "/",
            )
            jsearch_fetch.assert_called_once()
            page = self.client.get("/")
            self.assertContains(page, "DubaiAI")
            self.assertNotContains(page, "HR Generalist")
            self.assertNotContains(page, "Product Manager of AI Applications")
            self.assertNotContains(page, "Head of Solutions Engineering")
            self.assertNotContains(page, "Risk Engineering")

    def test_extra_ats_and_government_feeds_and_parallel_enrichment(self):
        def fake_get(url, **kwargs):
            if "recruitee.com" in url:
                return self._mock_response({"offers": [{
                    "id": 10, "title": "AI/ML Engineer", "city": "Amsterdam", "country": "Remote",
                    "description": "Python ML", "careers_url": "https://acme.recruitee.com/o/ai",
                    "remote": True,
                }]})
            if "smartrecruiters.com" in url:
                return self._mock_response({"content": [{
                    "id": "sr-1", "name": "Backend Engineer",
                    "company": {"name": "SmartCo"},
                    "location": {"city": "Berlin", "country": "Germany", "remote": False},
                    "typeOfEmployment": {"label": "Full-time"},
                }]})
            if "workable.com" in url:
                return self._mock_response({"jobs": [{
                    "shortcode": "W1", "title": "Backend Engineer", "city": "London", "country": "UK",
                    "telecommuting": True, "url": "https://apply.workable.com/workco/j/W1/",
                    "employment_type": "Full-time",
                }]})
            if "usajobs.gov" in url:
                return self._mock_response({"SearchResult": {"SearchResultItems": [{
                    "MatchedObjectId": "usa-1",
                    "MatchedObjectDescriptor": {
                        "PositionTitle": "AI/ML Engineer",
                        "OrganizationName": "NSF",
                        "PositionLocationDisplay": "Remote",
                        "ApplyURI": ["https://www.usajobs.gov/job/1"],
                        "PositionRemuneration": [{"MinimumRange": "130000", "MaximumRange": "160000", "RateIntervalCode": "PA"}],
                        "UserArea": {"Details": {"JobSummary": "Federal AI research."}},
                    },
                }]}})
            if "jobsuche.api.bund.dev" in url:
                return self._mock_response({"stellenangebote": [{
                    "hashId": "ba-1",
                    "titel": "Backend Engineer",
                    "arbeitgeber": "BundTech",
                    "arbeitsort": {"ort": "Berlin", "land": "Germany"},
                    "externeUrl": "https://example.de/jobs/ba-1",
                }]})
            return self._mock_response({"jobs": []})

        with override_settings(
            ATS_GREENHOUSE_BOARDS=(),
            ATS_LEVER_SITES=(),
            ATS_ASHBY_BOARDS=(),
            ATS_RECRUITEE_COMPANIES=("acme",),
            ATS_SMARTRECRUITERS_COMPANIES=("smartco",),
            ATS_WORKABLE_COMPANIES=("workco",),
            USAJOBS_API_KEY="usa-key",
            USAJOBS_USER_AGENT="fitjectory@example.com",
            ARBEITSAGENTUR_API_KEY="ba-key",
        ), patch("tracker.job_feeds.requests.get", side_effect=fake_get), \
                patch("tracker.jobs.classify_jobs_visa", return_value={}) as visa_mock, \
                patch("tracker.jobs.classify_jobs_experience", return_value={}) as exp_mock:
            self.assertRedirects(
                self.client.post("/", {"action": "search", "role": "AI/ML Engineer", "market": "Remote"}),
                "/",
            )
            remote_page = self.client.get("/")
            self.assertContains(remote_page, "Recruitee")
            self.assertContains(remote_page, "USAJOBS")
            visa_mock.assert_called_once()
            exp_mock.assert_called_once()

            cache.clear()
            self.assertRedirects(
                self.client.post("/", {"action": "search", "role": "Backend Engineer", "market": "Germany"}),
                "/",
            )
            de_page = self.client.get("/")
            self.assertContains(de_page, "SmartRecruiters")
            self.assertContains(de_page, "Arbeitsagentur")

    def test_location_specific_top_5_ats_selection(self):
        from tracker.job_feeds import _select_fetchers

        with override_settings(
            ATS_GREENHOUSE_BOARDS=(),
            ATS_LEVER_SITES=(),
            ATS_ASHBY_BOARDS=(),
            ATS_RECRUITEE_COMPANIES=(),
            ATS_SMARTRECRUITERS_COMPANIES=(),
            ATS_WORKABLE_COMPANIES=(),
        ):
            dubai_names = [name for name, _ in _select_fetchers("AI/ML Engineer", "Dubai")]
            self.assertIn("Greenhouse:careem", dubai_names)
            self.assertIn("SmartRecruiters:DeliveryHero", dubai_names)

            india_names = [name for name, _ in _select_fetchers("AI/ML Engineer", "India")]
            self.assertIn("Lever:meesho", india_names)
            self.assertIn("Lever:cred", india_names)

            germany_names = [name for name, _ in _select_fetchers("Backend Engineer", "Germany")]
            self.assertIn("Greenhouse:celonis", germany_names)
            self.assertIn("SmartRecruiters:BoschGroup", germany_names)
