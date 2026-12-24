# Uninstall

!!! danger "This permanently deletes all ACI records"
    Removing the app's data deletes every fabric, tenant, contract, change, and the history of what changed. Your devices, VLANs, VRFs, and other core Nautobot records stay. Your real fabric is not affected.

## Before you start

1. Back up the database.
2. [Download the design](../user/api_guide.md#download-a-design) of each fabric and orchestrator if you may want it later. Add `include_discovered=true` to include everything. To restore links to devices, VRFs, and VLANs later, you also need the same core aliases.
3. Try these steps on a copy of the database first.
4. Plan a maintenance window. Removing the tables took about five minutes on a development machine, with little output while it ran.

## Remove the data

Keep the app installed and enabled for this section. Its code is needed to remove its own tables.

1. Remove the app's tables:

    ```shell
    nautobot-server migrate nautobot_aci_models zero
    ```

2. Remove what the app added to shared Nautobot tables. Run `nautobot-server nbshell` and paste:

    ```python
    from django.contrib.contenttypes.models import ContentType
    from nautobot.extras.models import (
        ApprovalWorkflowDefinition, Job, MetadataChoice, ObjectMetadata, ScheduledJob
    )
    from nautobot.users.models import ObjectPermission

    app_types = ContentType.objects.filter(app_label="nautobot_aci_models")
    ObjectMetadata.objects.filter(assigned_object_type__in=app_types).delete()
    MetadataChoice.objects.filter(value__startswith="ACI Models: ").delete()
    ObjectPermission.objects.filter(name__startswith="ACI Models - ").delete()
    ScheduledJob.objects.filter(job_model__module_name="nautobot_aci_models.jobs").delete()
    ApprovalWorkflowDefinition.objects.filter(
        name="ACI: Approve Fabric Changes", approval_workflows__isnull=True
    ).delete()
    Job.objects.filter(module_name="nautobot_aci_models.jobs").delete()
    ```

    This keeps the statuses and metadata types, because other apps may use them. Any permissions you created yourself, the group `ACI Change Approvers`, and an approval definition that was ever used are also kept. Remove those in **Admin** and under **Approvals**.

These steps were tested on Nautobot 3.1.0 with PostgreSQL, on a database with about 9,000 imported records. If you use version 1.0.0, upgrade first. The migration command fails in that version.

## Remove the app

1. Delete `"nautobot_aci_models"` from `PLUGINS` in `nautobot_config.py`.
2. Uninstall the package on every server, and remove it from `local_requirements.txt` if you added it there:

    ```shell
    pip uninstall nautobot-aci-models
    ```

3. Run `nautobot-server post_upgrade`.
4. Restart Nautobot, the workers, and the scheduler.

The **Cisco ACI** menu is now gone.

## Turn it off without deleting data

Do only step 1 and step 4 of [Remove the app](#remove-the-app). The tables stay, and the data returns if you enable the app again.
