# Releasing

`pip install vacuity` does not work yet, because the package has not been published to PyPI. The
machinery to publish it is already in `.github/workflows/publish.yml`; this page is the checklist for
using it.

## One-time setup

The workflow publishes through **Trusted Publishing**, so no API token is stored in the repository.
PyPI has to know which repository and workflow it should trust:

1. Sign in at <https://pypi.org/manage/account/publishing/>.
2. Add a pending publisher with these values:

   | Field | Value |
   |---|---|
   | PyPI Project Name | `vacuity` |
   | Owner | `cndoin` |
   | Repository name | `vacuity` |
   | Workflow name | `publish.yml` |
   | Environment name | `pypi` |

3. In this repository, create an environment named `pypi`
   (Settings → Environments → New environment). Adding required reviewers here is a reasonable
   extra guard, since a published version can never be deleted.

After that, nothing else needs configuring — the workflow requests a short-lived OIDC token at run
time.

## Publishing a version

1. Bump `version` in `pyproject.toml` and commit it. The workflow refuses to run if the version you
   type at dispatch does not match the file, which is the guard against publishing the wrong build.
2. Go to Actions → **publish** → *Run workflow*.
3. Type the exact version from step 1 into the `confirm` field.

The `build` job runs before anything is uploaded, and it will stop the release if:

- `python -m build` produces a wheel that fails `twine check`;
- the wheel cannot be installed into a fresh venv;
- `vacuity --help` does not work after installing the wheel;
- `vacuity scan` **exits 0** on a planted tautology (that would mean the tool cannot detect the very
  thing it exists to detect).

Only if all four pass does the `publish` job run.

## After publishing

Update the install instructions in `README.md` back to the plain form:

```
pip install vacuity
pip install 'vacuity[verify]'   # adds pytest for the mutation pass
```

The clone-based instructions currently in the README exist only because the PyPI name is not yet
taken up; they are not the intended long-term path.

## Why this is manual

A version uploaded to PyPI cannot be modified or removed. Triggering on a tag push means a mistyped
tag at an inconvenient hour becomes permanent. The version-confirmation input makes that mistake
impossible to make silently.
