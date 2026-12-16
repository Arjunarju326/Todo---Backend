from django.core.management.base import BaseCommand

from api.niva.services.rag.pgvector_backend import backfill_chunk_vectors


class Command(BaseCommand):
    help = "Create pgvector column/HNSW index if supported and backfill chunk vectors."

    def add_arguments(self, parser):
        parser.add_argument("--batch-size", type=int, default=500)

    def handle(self, *args, **options):
        out = backfill_chunk_vectors(batch_size=options["batch_size"])
        self.stdout.write(str(out))
