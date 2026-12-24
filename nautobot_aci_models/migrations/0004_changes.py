"""Turn review plans into changes, keeping the ones that were saved as history."""

from django.db import migrations


class Migration(migrations.Migration):
    """Rename first, so existing rows are carried over."""

    dependencies = [
        ("nautobot_aci_models", "0003_controller_population"),
    ]

    operations = [
        migrations.RenameModel(old_name="ReviewPlan", new_name="Change"),
        migrations.RenameField(model_name="change", old_name="plan_kind", new_name="kind"),
        migrations.RenameField(model_name="change", old_name="commit_result", new_name="result"),
        migrations.RenameField(model_name="change", old_name="committed_at", new_name="completed_at"),
        migrations.RenameField(model_name="finding", old_name="review_plan", new_name="change"),
    ]
