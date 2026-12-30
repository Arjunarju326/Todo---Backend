import json

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from api.niva.services.personalization import delete_all_niva_data, export_all_niva_data


class Command(BaseCommand):
    help = "Export or delete all Niva data for one user. Usage: niva_user_data export|delete --user ID [--out file] [--confirm]"

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["export", "delete"])
        parser.add_argument("--user", type=int, required=True)
        parser.add_argument("--out", default="")
        parser.add_argument("--confirm", action="store_true")

    def handle(self, *args, action, user, out, confirm, **opts):
        u = get_user_model().objects.filter(id=user).first()
        if not u:
            raise CommandError(f"No user {user}")
        if action == "export":
            data = json.dumps(export_all_niva_data(u), default=str, indent=2)
            if out:
                with open(out, "w", encoding="utf-8") as fh:
                    fh.write(data)
                self.stdout.write(f"Wrote {out}")
            else:
                self.stdout.write(data)
            return
        if not confirm:
            raise CommandError("Refusing to delete without --confirm")
        receipt = delete_all_niva_data(u)
        self.stdout.write(json.dumps({"user": user, "deleted": receipt}))
