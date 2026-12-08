"""The web process's addresses."""

from django.urls import path

from footfall.web import views

urlpatterns = [
    path("", views.root),
    path("setup", views.setup),
    path("setup/owner", views.owner),
    path("setup/app", views.created),
    path("setup/installed", views.installed),
    path("static/footfall.css", views.stylesheet),
    path("health", views.health),
]
