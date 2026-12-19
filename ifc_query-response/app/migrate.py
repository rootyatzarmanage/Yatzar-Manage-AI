"""Apply the upstream schema to the local PostgreSQL database."""
import settings
import django
from django.core.management import call_command

if __name__ == "__main__":
    django.setup()
    call_command("migrate", interactive=False, skip_checks=True)
