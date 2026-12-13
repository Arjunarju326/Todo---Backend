from django.core.management.base import BaseCommand

from api.niva.services.project_index import learn_project


class Command(BaseCommand):
    help = "Index Dayflow screens, models, URLs, and schema for Niva project_search."

    def add_arguments(self, parser):
        parser.add_argument(
            "--embed",
            action="store_true",
            help="Also call the embedding API for changed chunks",
        )

    def handle(self, *args, **options):
        summary = learn_project(force_embed=bool(options["embed"]))
        self.stdout.write(self.style.SUCCESS(f"Learn Project {summary}"))
