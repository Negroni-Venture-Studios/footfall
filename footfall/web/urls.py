"""The web process's addresses."""

from django.urls import path

from footfall.web import views

urlpatterns = [path("health", views.health)]
