from django.db import migrations, models


class Migration(migrations.Migration):
    # Nullable columns without defaults: metadata-only on Postgres, no rewrite.
    dependencies = [
        ("ingest", "0059_indexerstate_value_text"),
    ]

    operations = [
        migrations.AddField(
            model_name="trackedcontract",
            name="contract_type",
            field=models.CharField(
                blank=True,
                choices=[
                    ("token", "Token"),
                    ("nft", "NFT"),
                    ("dex", "DEX"),
                    ("lending", "Lending"),
                    ("custom", "Custom"),
                ],
                help_text="Kind of contract; unset is reported as 'custom'",
                max_length=16,
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="trackedcontract",
            name="creator",
            field=models.CharField(
                blank=True,
                help_text="Stellar address that deployed the contract",
                max_length=56,
                null=True,
            ),
        ),
    ]
