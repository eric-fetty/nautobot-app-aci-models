# Upgrade

Use this procedure for every version.

!!! note "After upgrading from 1.0.0"
    - Open **Cisco ACI > ACI Settings** and select **Apply** again for any collection schedule. Schedules created in 1.0.0 could not run.
    - Review plans are now called *changes*. Plans you saved are kept, and unused previews are deleted after a day.
    - Export artifacts and vendor plan exports are gone, and so are the REST endpoints `plans/`, `exports/`, and `artifacts/`. Scripts must use `changes/` and `fabrics/{id}/design/`. See [Automating with the REST API](../user/api_guide.md).
    - Every fabric and orchestrator now needs a status. The upgrade makes those without one *Active*.
    - Nothing can change a fabric until you [turn that on](deployments.md).

1. **Read the [release notes](release_notes/index.md)** for every version between yours and the new one. Then check the [Compatibility Matrix](compatibility_matrix.md) against your Nautobot version.
2. **Back up the database.** This is the only way to go back. See [If something goes wrong](#if-something-goes-wrong).
3. **Try it on a copy first** if you can.
4. **Install the new version** on every server that runs Nautobot, a worker, or the scheduler. Replace `<commit>` with the commit you want:

    ```shell
    pip install --upgrade --force-reinstall --no-deps \
      "git+https://github.com/eric-fetty/nautobot-app-aci-models.git@<commit>"
    ```

    The extra options make `pip` replace the app even when the version number has not changed.

5. **Update the database and static files:**

    ```shell
    nautobot-server post_upgrade
    ```

6. **Restart Nautobot, the workers, and the scheduler together.** Mixed versions can make jobs fail.
7. **Check it.** Open **Cisco ACI > ACI Overview**, then a fabric's **Mapping Checklist**.

Drafts made before the upgrade may no longer work. Draft them again.

## Version numbers

The project follows [Semantic Versioning](https://semver.org/). Patch releases fix bugs, minor releases add features, and major releases may break existing integrations.

## If something goes wrong

Restore the database backup *and* reinstall the previous version of the app. Do not go back by reversing database migrations, because that can delete records the older version cannot store.
