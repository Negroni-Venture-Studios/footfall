"""The web process's addresses."""

from django.urls import path

from footfall.web import setup, views

urlpatterns = [
    path("", views.root),
    path("setup", setup.setup),
    path("setup/owner", setup.owner),
    path("setup/app", setup.created),
    path("setup/installed", setup.installed),
    path("static/footfall.css", views.stylesheet),
    path("health", views.health),
]
