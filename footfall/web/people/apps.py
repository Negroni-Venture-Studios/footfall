"""The Django app that holds the people the OAuth server knows."""

from django.apps import AppConfig


class PeopleConfig(AppConfig):
    name = "footfall.web.people"
    label = "people"
