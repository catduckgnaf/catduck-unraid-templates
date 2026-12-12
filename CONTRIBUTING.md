# Contributing a template

Open a pull request that adds `templates/<name>.xml` (and `templates/img/<name>.png`). The `validate` check must pass.

## Image picker (required)

Every template either lets the user pick an image or says why it cannot.

- **Two or more images** (for example NVIDIA, Intel/AMD and CPU builds, or stable and develop): add one `<Branch>` per image, each with a `<Tag>` and a `<TagDescription>`. Apps then asks which one to install. Say in each description what to change in Extra Parameters or devices for that image, if anything.
- **Only one image**: add an XML comment right after `<Repository>`: `<!-- single-image: why there is only one -->`. This is an explicit acknowledgement, so a missing picker is a decision and not an oversight.

The check fails if neither is present, if a `<Branch>` has no `<TagDescription>`, or if a template has a picker and still carries the single-image comment.

## Other checks

Support or Project link, HTTP(S) URLs, a WebUI port that exists, no pinned version or digest in `<Repository>` or `<Branch>`, and masked secrets. Run `python3 .github/scripts/check.py --files templates/*.xml` locally.

## Templates that follow an upstream template

`.github/scripts/check_upstream_template.py` lists them (currently `subgen.xml`). A daily workflow compares our copy with the maintainer's and opens one `upstream-template` issue with the diff when they differ. It only notifies; it never edits a template.
