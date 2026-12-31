import os
import re
from urllib.parse import urlsplit
from zipfile import ZipFile

from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib.auth.models import User
from docx import Document
from pypdf import PdfReader

from tracker.gemini import MAX_SOURCE_CHARS

ROLES = {
    "aiml": "AI/ML Engineer",
    "sde": "Software Development Engineer",
    "backend": "Backend Engineer",
    "frontend": "Frontend Engineer",
    "fullstack": "Full Stack Engineer",
    "data_scientist": "Data Scientist",
    "data_engineer": "Data Engineer",
    "data_analyst": "Data Analyst",
    "devops": "DevOps / SRE Engineer",
    "cloud": "Cloud Engineer",
    "security": "Cybersecurity Engineer",
    "mobile": "Mobile Developer",
    "qa": "QA / SDET Engineer",
    "pm": "Product Manager",
    "design": "UI/UX Designer",
}
MARKETS = (
    "India",
    "Dubai",
    "Singapore",
    "United States",
    "United Kingdom",
    "Canada",
    "Germany",
    "Australia",
    "Remote",
)
EXPERIENCE_LEVELS = (
    ("", "Any experience"),
    ("internship", "Internship"),
    ("entry", "Entry / Junior (0-2 yrs)"),
    ("mid", "Mid-level (2-5 yrs)"),
    ("senior", "Senior (5+ yrs)"),
)
EMPLOYMENT_TYPES = (
    ("", "Any job type"),
    ("FULLTIME", "Full-time"),
    ("CONTRACTOR", "Contract"),
    ("PARTTIME", "Part-time"),
    ("INTERN", "Internship"),
)
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
DOCX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class EmailLogin(AuthenticationForm):
    username = forms.EmailField(label="Email", max_length=150)

    def clean(self):
        if "username" in self.cleaned_data:
            self.cleaned_data["username"] = self.cleaned_data["username"].lower()
        return super().clean()


class Signup(UserCreationForm):
    username = forms.EmailField(label="Email", max_length=150)

    class Meta(UserCreationForm.Meta):
        fields = ("username",)

    def clean_username(self):
        return super().clean_username().lower()

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = user.username
        if commit:
            user.save()
        return user


class ProfileForm(forms.Form):
    resume_file = forms.FileField(label="Upload resume (PDF or DOCX, up to 5 MB)", required=False)
    remove_resume_file = forms.BooleanField(label="Remove saved resume file", required=False)
    github_url = forms.URLField(label="GitHub profile URL", required=False, max_length=200,
                                assume_scheme="https")
    linkedin_url = forms.URLField(
        label="LinkedIn profile URL", required=False, max_length=200, assume_scheme="https",
    )

    def clean_resume_file(self):
        return self.parse_upload(self.cleaned_data["resume_file"])

    def clean_github_url(self):
        url = self.cleaned_data["github_url"]
        if not url:
            return ""
        parsed = urlsplit(url)
        if (parsed.scheme not in {"http", "https"} or parsed.netloc.lower() not in {"github.com", "www.github.com"}
                or not re.fullmatch(r"/[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,37}[a-zA-Z0-9])?/?", parsed.path)):
            raise forms.ValidationError("Enter a GitHub profile URL such as github.com/your-name.")
        return f"https://github.com{parsed.path.rstrip('/').lower()}"

    def clean_linkedin_url(self):
        url = self.cleaned_data["linkedin_url"]
        if not url:
            return ""
        parsed = urlsplit(url)
        if (parsed.scheme not in {"http", "https"}
                or not re.fullmatch(r"(?:[a-z]{2,3}\.)?linkedin\.com", parsed.netloc.lower())
                or not re.fullmatch(r"/in/[a-zA-Z0-9_%.-]+/?", parsed.path)):
            raise forms.ValidationError("Enter a LinkedIn personal profile URL such as linkedin.com/in/your-name.")
        return f"https://www.linkedin.com{parsed.path.rstrip('/')}"

    @staticmethod
    def _safe_filename(name, fallback):
        base = os.path.basename((name or "").replace("\\", "/")).strip()
        cleaned = re.sub(r'[^a-zA-Z0-9._ -]+', "_", base).strip(" .")
        return (cleaned or fallback)[:200]

    @classmethod
    def parse_upload(cls, upload):
        if not upload:
            return None
        if upload.size > MAX_UPLOAD_BYTES:
            raise forms.ValidationError("Choose a file up to 5 MB.")
        try:
            raw = upload.read(MAX_UPLOAD_BYTES + 1)
            if len(raw) > MAX_UPLOAD_BYTES:
                raise ValueError()
            upload.seek(0)
            lower_name = upload.name.lower()
            if lower_name.endswith(".pdf"):
                reader = PdfReader(upload)
                if reader.is_encrypted or len(reader.pages) > 50:
                    raise ValueError()
                text = "\n".join(page.extract_text() or "" for page in reader.pages)
                content_type = "application/pdf"
                fallback_name = "resume.pdf"
            elif lower_name.endswith(".docx"):
                with ZipFile(upload) as archive:
                    if sum(item.file_size for item in archive.infolist()) > 30 * 1024 * 1024:
                        raise ValueError()
                upload.seek(0)
                document = Document(upload)
                lines = [p.text for p in document.paragraphs]
                lines.extend(cell.text for table in document.tables for row in table.rows for cell in row.cells)
                text = "\n".join(lines)
                content_type = DOCX_CONTENT_TYPE
                fallback_name = "resume.docx"
            else:
                raise ValueError()
        except Exception as error:
            raise forms.ValidationError("Upload an unlocked PDF or DOCX file (up to 5 MB).") from error
        if len(text.strip()) < 10:
            raise forms.ValidationError("No readable text was found in this file. Upload a text-based PDF or DOCX.")
        truncated = len(text) > MAX_SOURCE_CHARS
        return {
            "text": text[:MAX_SOURCE_CHARS],
            "truncated": truncated,
            "filename": cls._safe_filename(upload.name, fallback_name),
            "content_type": content_type,
            "size": len(raw),
            "data": raw,
        }


ROLE_KEYS_BY_LABEL = {label.casefold(): key for key, label in ROLES.items()}
MARKET_BY_CASEFOLD = {market.casefold(): market for market in MARKETS}


class SearchForm(forms.Form):
    role = forms.CharField(
        label="Role",
        required=False,
        max_length=80,
        widget=forms.TextInput(attrs={
            "list": "role-options",
            "placeholder": "Select or type any role, e.g. Rust Developer",
            "autocomplete": "off",
        }),
    )
    custom_role = forms.CharField(required=False, max_length=80, widget=forms.HiddenInput())
    market = forms.CharField(
        label="Location",
        required=False,
        max_length=80,
        widget=forms.TextInput(attrs={
            "list": "market-options",
            "placeholder": "Select or type any city/country, e.g. Toronto",
            "autocomplete": "off",
        }),
    )
    custom_market = forms.CharField(required=False, max_length=80, widget=forms.HiddenInput())
    experience_level = forms.ChoiceField(label="Experience level", choices=EXPERIENCE_LEVELS, required=False)
    employment_type = forms.ChoiceField(label="Job type", choices=EMPLOYMENT_TYPES, required=False)
    use_resume = forms.BooleanField(label="Use my resume context", required=False)

    def clean_role(self):
        return " ".join((self.cleaned_data.get("role") or "").split())

    def clean_market(self):
        return " ".join((self.cleaned_data.get("market") or "").split())

    def clean_custom_role(self):
        return " ".join((self.cleaned_data.get("custom_role") or "").split())

    def clean_custom_market(self):
        return " ".join((self.cleaned_data.get("custom_market") or "").split())

    def clean_experience_level(self):
        return self.cleaned_data.get("experience_level") or ""

    def clean_employment_type(self):
        return self.cleaned_data.get("employment_type") or ""

    def clean(self):
        cleaned = super().clean()
        raw_role = cleaned.get("custom_role") or cleaned.get("role") or ""
        if not raw_role:
            cleaned["role"] = "aiml"
            cleaned["custom_role"] = ""
        elif raw_role in ROLES:
            cleaned["role"] = raw_role
            cleaned["custom_role"] = ""
        elif raw_role.casefold() in ROLE_KEYS_BY_LABEL:
            cleaned["role"] = ROLE_KEYS_BY_LABEL[raw_role.casefold()]
            cleaned["custom_role"] = ""
        else:
            cleaned["role"] = "aiml"
            cleaned["custom_role"] = raw_role

        raw_market = cleaned.get("custom_market") or cleaned.get("market") or ""
        if not raw_market:
            cleaned["market"] = "India"
            cleaned["custom_market"] = ""
        elif raw_market.casefold() in MARKET_BY_CASEFOLD:
            cleaned["market"] = MARKET_BY_CASEFOLD[raw_market.casefold()]
            cleaned["custom_market"] = ""
        else:
            cleaned["market"] = "India"
            cleaned["custom_market"] = raw_market
        return cleaned


class JobForm(forms.Form):
    title = forms.CharField(required=False, max_length=200)
    company = forms.CharField(required=False, max_length=200)
    url = forms.URLField(required=False, max_length=200, assume_scheme="https")
    description = forms.CharField(min_length=40, max_length=30000, widget=forms.Textarea(attrs={"rows": 8}))

    def clean_description(self):
        return self.cleaned_data["description"].replace("\r\n", "\n").replace("\r", "\n")

    def clean_url(self):
        url = self.cleaned_data["url"]
        if url and not url.lower().startswith(("https://", "http://")):
            raise forms.ValidationError("Enter an HTTP or HTTPS listing link.")
        return url


class JobURLForm(forms.Form):
    url = forms.URLField(label="Job listing URL", max_length=2048, assume_scheme="https")

    def clean_url(self):
        url = self.cleaned_data["url"]
        if urlsplit(url).scheme not in {"https", "http"}:
            raise forms.ValidationError("Enter an HTTP or HTTPS job listing URL.")
        return url
