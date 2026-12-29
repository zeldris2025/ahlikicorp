"""Let an admin who lost both phone and recovery codes set up MFA again."""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from accounts.mfa import remove_devices


class Command(BaseCommand):
    help = "Remove an admin's authenticator and recovery codes; they set up a new one at the next sign-in."

    def add_arguments(self, parser):
        parser.add_argument('username')

    def handle(self, *args, **options):
        User = get_user_model()
        try:
            user = User.objects.get(username=options['username'])
        except User.DoesNotExist:
            raise CommandError(f'No account has the username "{options["username"]}".')
        remove_devices(user)
        self.stdout.write(self.style.SUCCESS(
            f'Two-step verification reset for "{user.username}". '
            'They should sign in and set it up again straight away.'
        ))
