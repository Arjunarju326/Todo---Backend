from django.core.management.base import BaseCommand, CommandError

from api.niva.flags import ALL_FLAGS, clear_flag_cache, flag


class Command(BaseCommand):
    help = "Show or flip Niva flags at runtime (no restart). Usage: niva_flag [NAME on|off|clear]"

    def add_arguments(self, parser):
        parser.add_argument("name", nargs="?")
        parser.add_argument("state", nargs="?", choices=["on", "off", "clear"])
        parser.add_argument("--note", default="")

    def handle(self, *args, name=None, state=None, note="", **opts):
        from api.models import NivaFlagOverride

        if name and state:
            name = name.upper()
            if name not in ALL_FLAGS:
                raise CommandError(f"Unknown flag {name}. Known: {', '.join(ALL_FLAGS)}")
            if state == "clear":
                NivaFlagOverride.objects.filter(name=name).delete()
            else:
                NivaFlagOverride.objects.update_or_create(
                    name=name, defaults={"enabled": state == "on", "note": note[:200]}
                )
            clear_flag_cache()
        overrides = dict(NivaFlagOverride.objects.values_list("name", "enabled"))
        for n in ALL_FLAGS:
            src = "override" if n in overrides else "env"
            self.stdout.write(f"{n:22} {'on ' if flag(n) else 'off'}  ({src})")
