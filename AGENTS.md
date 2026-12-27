# Unraid Community Applications templates

Start with [CONTRIBUTING.md](CONTRIBUTING.md). The XML under `templates/` is what users install. Keep installation defaults portable, not specific to a contributor's server.

## Editing a template

- Check the upstream image's documented ports, mounts and environment variables. Match the WebUI port to the template and keep credentials masked and empty.
- Use a `Branch` with a `Tag` and `TagDescription` for each choice. Explain device or parameter changes in the description. For one image, put the required `single-image` comment immediately after `Repository` instead.
- Preserve existing config keys when possible. Explain any migration rather than silently moving persistent data. Keep icons under `templates/img/`.

## Checks

Run `python3 .github/scripts/check.py --files templates/*.xml` from the root. XML syntax alone does not verify the image picker or port mappings.

For validator changes, add a passing and a failing case and run `python3 -m unittest discover -s .github/scripts -p 'test_check.py'`. See `.github/workflows/validate.yml` for image-specific checks. Publishing an image or installing a template on a live server is not a validation step.
