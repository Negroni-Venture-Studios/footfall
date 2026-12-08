"""The web process's addresses."""

from django.urls import path

from footfall.web import setup, signin, views

urlpatterns = [
    path("", views.root),
    path("setup", setup.setup),
    path("setup/owner", setup.owner),
    path("setup/app", setup.created),
    path("setup/installed", setup.installed),
    path("signin", signin.signin),
    path("signin/github", signin.signin_github),
    path("signin/callback", signin.signin_callback),
    path("signout", signin.signout),
    path("static/footfall.css", views.stylesheet),
    path("health", views.health),
]
