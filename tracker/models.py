from django.conf import settings
from django.db import models


class Profile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    resume = models.TextField(blank=True)
    github_url = models.URLField(blank=True)
    linkedin_url = models.URLField(blank=True)
    linkedin_pdf_text = models.TextField(blank=True)
    linkedin_text = models.TextField(blank=True)
    skills = models.TextField(blank=True)
    role = models.CharField(max_length=30, default="aiml")
    custom_role = models.CharField(max_length=80, blank=True)
    market = models.CharField(max_length=30, default="India")
    custom_market = models.CharField(max_length=80, blank=True)
    experience_level = models.CharField(max_length=30, blank=True)
    employment_type = models.CharField(max_length=30, blank=True)
    search_with_resume = models.BooleanField(default=False)
    ai_evidence = models.JSONField(default=dict, blank=True)
    evidence_digest = models.CharField(max_length=64, blank=True)
    rag_user_id = models.CharField(max_length=64, blank=True)
    rag_resume_doc_id = models.CharField(max_length=128, blank=True)
    rag_session_id = models.CharField(max_length=128, blank=True)


class ProfileDocument(models.Model):
    KIND_CHOICES = [("resume", "Resume"), ("linkedin_pdf", "LinkedIn PDF")]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    filename = models.CharField(max_length=255)
    content_type = models.CharField(max_length=120)
    size = models.PositiveIntegerField()
    data = models.BinaryField()
    uploaded_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "kind"], name="one_document_per_kind"),
        ]


class Connection(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    provider = models.CharField(max_length=20)
    subject = models.CharField(max_length=255)
    name = models.CharField(max_length=255)
    suggestions = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "provider"], name="one_provider_per_user"),
            models.UniqueConstraint(fields=["provider", "subject"], name="one_owner_per_account"),
        ]


class Analysis(models.Model):
    job_key = models.CharField(max_length=64, blank=True, db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    title = models.CharField(max_length=200, blank=True)
    company = models.CharField(max_length=200, blank=True)
    url = models.URLField(blank=True)
    description = models.TextField()
    result = models.JSONField()
    rag_doc_id = models.CharField(max_length=128, blank=True)
    created = models.DateTimeField(auto_now_add=True)


class JobSearchCache(models.Model):
    role = models.CharField(max_length=30)
    market = models.CharField(max_length=30)
    jobs = models.JSONField(default=list)
    fetched_at = models.DateTimeField(null=True)
    retry_at = models.DateTimeField(null=True)
    error = models.CharField(max_length=200, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["role", "market"], name="unique_job_search"),
        ]
