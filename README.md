# rapid-infra

This is the RAPID infra repo, where we deploy the AWS resources needed for RAPID at scale.

## Development

The repo has a [dev container](https://containers.dev/) (`.devcontainer/`) with Python and the
AWS CLI; open the folder in it from VS Code ("Dev Containers: Open Folder in Container...") or in
a GitHub Codespace. Outside it, `./tools/setup.sh` creates `.venv` and installs the pre-commit
hooks, or by hand:

```console
uv venv --python 3.13 .venv && source .venv/bin/activate   # or python3.13 -m venv .venv
pip install -r requirements.txt -r requirements-dev.txt
pre-commit install

python -m pytest tests/ -v               # unit tests
pre-commit run --all-files
```
