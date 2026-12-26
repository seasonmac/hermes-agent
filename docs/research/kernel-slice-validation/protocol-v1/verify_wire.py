"""Check the frozen wire examples offline with the Draft 2020-12 validator."""

import json
from pathlib import Path

from jsonschema import Draft202012Validator


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate property {key!r}")
        obj[key] = value
    return obj


def reject_number(token):
    raise ValueError(f"expected an integer literal, got {token!r}")


def parse_wire(source):
    return json.loads(
        source,
        object_pairs_hook=unique_object,
        parse_float=reject_number,
        parse_constant=reject_number,
    )


def main():
    directory = Path(__file__).resolve().parent
    schema = parse_wire((directory / "message.schema.json").read_text(encoding="utf-8"))
    cases = parse_wire((directory / "wire-cases.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)

    for name, message in cases["valid"].items():
        validator.validate(message)
        print(f"accepted {name}")

    for case in cases["invalid"]:
        message = dict(cases["valid"][case["based_on"]])
        for name in case.get("omit", []):
            del message[name]
        message.update(case.get("set", {}))
        if validator.is_valid(message):
            raise SystemExit(f"unexpectedly accepted {case['name']}")
        print(f"rejected {case['name']}")

    for name, source in cases["invalid_json"].items():
        try:
            parse_wire(source)
        except ValueError:
            print(f"rejected {name}")
        else:
            raise SystemExit(f"unexpectedly decoded {name}")


if __name__ == "__main__":
    main()
