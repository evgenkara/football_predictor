import json

from django.core.management.base import BaseCommand
from django.core.serializers.json import DjangoJSONEncoder

from provider_data.services.observability import provider_pipeline_report


class Command(BaseCommand):
    help = "Read-only provider quota/request/coverage/scheduler report."

    def handle(self, *args, **options):
        self.stdout.write(json.dumps(
            provider_pipeline_report(),
            cls=DjangoJSONEncoder,
            ensure_ascii=False,
            indent=2,
        ))
