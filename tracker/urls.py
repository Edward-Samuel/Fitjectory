from django.contrib.auth.views import LoginView, LogoutView
from django.templatetags.static import static
from django.urls import path
from django.views.generic import RedirectView

from tracker import views
from tracker.forms import EmailLogin

urlpatterns = [
    path("help-chat/", views.help_chat, name="help_chat"),
    path("help-chat/clear/", views.help_chat_clear, name="help_chat_clear"),
    path("favicon.ico", RedirectView.as_view(url=static("favicon.ico"))),
    path("", views.home, name="home"),
    path("profile/", views.profile_view, name="profile"),
    path("profile/resume/remove/", views.remove_resume, name="remove_resume"),
    path("profile/document/<str:kind>/", views.download_document, name="download_document"),
    path("login/", LoginView.as_view(template_name="auth.html", authentication_form=EmailLogin,
                                   extra_context={"title": "Sign in"}), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("signup/", views.signup, name="signup"),
    path("jobs/<int:cache_id>/<str:job_key>/", views.job_detail, name="job_detail"),
    path("analyze/", views.analyze, name="analyze"),
    path("analysis/<int:pk>/", views.analysis, name="analysis"),
    path("analysis/<int:pk>/rerun/", views.rerun, name="rerun"),
    path("analysis/<int:pk>/delete/", views.delete_analysis, name="delete_analysis"),
    path("analysis/<int:pk>/export/", views.export_analysis, name="export_analysis"),
    path("profile/github/confirm/", views.confirm_github_skills, name="confirm_github_skills"),
    path("profile/github/remove/", views.remove_github_skill, name="remove_github_skill"),
    path("profile/github/import/", views.import_github, name="import_github"),
    path("connect/<str:provider>/", views.connect, name="connect"),
    path("connect/<str:provider>/callback/", views.callback, name="callback"),
    path("disconnect/<str:provider>/", views.disconnect, name="disconnect"),
    path("account/delete/", views.delete_account, name="delete_account"),
]
