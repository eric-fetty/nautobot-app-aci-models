# Contributing to the App

The project is packaged with a light [development environment](dev_environment.md) based on `docker-compose` to help with the local development of the project and to run tests.

The project uses these tools:

- Python linting and formatting: `pylint` and `ruff`.
- YAML linting is done with `yamllint`.
- Django unit test to ensure the app is working properly.
- Django Template linting: `djlint`
- Django Template formatting: `djhtml`

Documentation is built using [mkdocs](https://www.mkdocs.org/). The [Docker based development environment](dev_environment.md#docker-development-environment) automatically starts a container hosting a live version of the documentation website on [http://localhost:8001](http://localhost:8001) that auto-refreshes when you make any changes to your local files.

Thank you for helping. You do not need to write code: bug reports, documentation fixes, and real-world ACI examples are all useful.

## Before You Start

- **Found a bug?** Open an [issue](https://github.com/eric-fetty/nautobot-app-aci-models/issues) with steps to reproduce it.
- **Want a feature?** Open an issue first, so you do not spend time on something that cannot be merged.
- **Small fix or typo?** Go straight to a pull request.

Use made-up data in issues, tests, and screenshots. The examples in these docs use a fabric named `east`, a tenant named `shop`, and addresses from `192.0.2.0/24`.

### Reporting a Security Problem

Do not put vulnerability details in a public issue. On the repository's **Security** tab, choose **Report a vulnerability** if it is offered. If it is not, email [eric@kingfetty.com](mailto:eric@kingfetty.com).

## Making a Change

1. Fork the repository and create a branch from `main`.
2. Start the [development environment](dev_environment.md).
3. Make the change. Add or update tests and documentation with it.
4. Add a [changelog fragment](#creating-changelog-fragments).
5. Run `invoke tests`, and fix anything it reports.
6. Open a pull request, and explain what changed and why.

## Updating Documentation

Pages are Markdown files in `docs/`. When you change what users see, update the matching page in the same pull request.

- Describe what the app does today. List gaps under [known limitations](../user/app_overview.md#known-limitations).
- Run every command and example before you publish it. Files in `docs/examples/` must work on a clean install.
- Screenshots go in `docs/images/`. Use the light theme, a browser window about 1360 pixels wide, and example data only. Hide the Django debug toolbar. Give every image alt text.
- Check your work with `invoke build-and-check-docs` and `invoke markdownlint`.

## Creating Changelog Fragments

All pull requests must include a changelog fragment file in the `./changes` directory. To create a fragment, use your GitHub issue number and fragment type as the filename. For example, `2362.added`. Valid fragment types are `added`, `breaking`, `changed`, `dependencies`, `deprecated`, `documentation`, `fixed`, `housekeeping`, `removed`, and `security`. The change summary is added to the file in plain text. Change summaries should be complete sentences, starting with a capital letter and ending with a period, and be in past tense. Each line of the change fragment will generate a single change entry in the release notes. Use multiple lines in the same file if your change needs to generate multiple release notes in the same category. If the change needs to create multiple entries in separate categories, create multiple files.

!!! example

    **Wrong**
    ```plaintext title="changes/1234.fixed"
    fix critical bug in documentation
    ```

    **Right**
    ```plaintext title="changes/1234.fixed"
    Fixed critical bug in documentation.
    ```

!!! example "Multiple Entry Example"

    This will generate 2 entries in the `fixed` category and one entry in the `changed` category.

    ```plaintext title="changes/1234.fixed"
    Fixed critical bug in documentation.
    Fixed release notes generation.
    ```

    ```plaintext title="changes/1234.changed"
    Changed release notes generation.
    ```

## Branching Policy

`main` is the only long-lived branch. Create your branch from `main` and open your pull request against it.

The project follows semantic versioning.

## Testing Standards

All contributions must include appropriate test coverage to ensure stability, prevent regressions, and maintain confidence in releases.

Testing standards include the following expectations:

- All new features **must** include relevant unit tests.
- Bug fixes **should** include tests that validate the reported issue and prevent regressions.
- Tests should be written using Nautobot's base test cases and follow existing project patterns.
- Existing tests **must not be broken** by a pull request.
- Pull requests that reduce overall test coverage may be requested to add additional tests before approval.
- Tests are expected to pass locally and in CI before a pull request is merged.

### Backporting to Older Releases

To request a fix for an older version, open an issue. A maintainer will create a release branch if one is needed.

## Release Policy

Nautobot ACI Models has currently no intended scheduled release schedule, and will release new features in minor versions.

The steps taken by maintainers when creating a new release are documented in the [release checklist](./release_checklist.md).
