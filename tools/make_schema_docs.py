"""
Write the generated files from the JSON Schemas in schema/src/ (src/config_schema.py):

- schema/rapid-config.schema.json: every schema in one draft-07 document, under definitions,
  plus AwsEnvConfig (env_config()) for an editor; each config file's first line names its root
  there (EDITOR_LINE)
- schema/openapi.json: every schema as an OpenAPI 3.1 document's components.schemas

    python tools/make_schema_docs.py

A unit test fails when a committed file is not what this writes.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from src.config_schema import SCHEMA_DIR, bundle  # noqa: E402

# The config files' root objects; any object they do not use is one the pipeline writes
ROOTS = ["AwsConfig", "SynapseTemplate"]
# A provider's entry in each config file, by root: a unit test loads each as infra/ does
EXAMPLES = {
    "AwsConfig": SCHEMA_DIR.parent / "config" / "aws" / "example.yaml",
    "SynapseTemplate": SCHEMA_DIR.parent / "config" / "synapse" / "example.yaml",
}
# A YAML editor (yaml-language-server) checks a file against the schema this comment names
EDITOR_LINE = "# yaml-language-server: $schema="
NOTE = "Written by tools/make_schema_docs.py from schema/src/: edit the files there, then run it."


def outputs() -> dict:
    """{path: text} of every generated file."""
    document = bundle()
    definitions = {**document["definitions"], "AwsEnvConfig": env_config(document["definitions"])}
    return {
        SCHEMA_DIR / "rapid-config.schema.json": _json({**document, "definitions": definitions}),
        SCHEMA_DIR / "openapi.json": _json(openapi(document)),
    }


def env_config(definitions: dict) -> dict:
    """
    The schema of one config/aws/{env}.yaml file on its own: AwsConfig with no key of a mapping
    required, since the Pulumi program deep-merges the file over base.yaml before it checks
    AwsConfig. A list item keeps its required keys, since the env file's list replaces base.yaml's.
    """
    found = _optional(definitions["AwsConfig"], definitions)
    found["title"] = "AWS env config"
    found["description"] = (
        "One `config/aws/{env}.yaml` file: the AwsConfig keys the environment changes, each "
        "optional. The Pulumi program deep-merges the file over `config/aws/base.yaml`, then "
        "checks the result against AwsConfig."
    )
    return found


def _optional(schema: dict, definitions: dict) -> dict:
    """A copy of a mapping's schema with no key required in it or in a mapping under it."""
    if "$ref" in schema:
        found = {**definitions[schema["$ref"].rpartition("/")[2]], **schema}
        del found["$ref"]
    else:
        found = dict(schema)
    found.pop("required", None)
    if "properties" in found:
        found["properties"] = {
            key: prop if prop.get("type") == "array" else _optional(prop, definitions)
            for key, prop in found["properties"].items()
        }
    return found


def _json(value) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def openapi(document: dict) -> dict:
    schemas = _json(document["definitions"]).replace('"#/definitions/', '"#/components/schemas/')
    return {
        "openapi": "3.1.0",
        "info": {
            "title": document["title"],
            "version": "1.0.0",
            "description": f"{document['description']} {NOTE}",
        },
        "components": {"schemas": json.loads(schemas)},
    }


def main() -> None:
    for path, text in outputs().items():
        path.write_text(text)


if __name__ == "__main__":
    main()
