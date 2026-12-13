"""Build the files for a deployment through the AWS console (no CLI or SAM needed).

Usage:  python scripts/console/package.py <artifact-bucket-name>

Writes to build/: one zip per function, the layer, the two workflow definitions,
tools.zip, and packaged templates that point at s3://<artifact-bucket-name>/.
Upload everything except the *.yaml files to that bucket, then create the stacks
`course-registration` (course-registration.yaml) and `course-registration-tools`
(tools.yaml) in the CloudFormation console.
"""
import re
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "build"


def write_zip(target, files):
    """files: (source path, name inside the zip). Sets Unix read permissions."""
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for source, name in files:
            info = zipfile.ZipInfo(name)
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, source.read_bytes())


def tree(folder, prefix="", pattern="*"):
    return [(p, prefix + p.relative_to(folder).as_posix())
            for p in sorted(folder.rglob(pattern))
            if p.is_file() and "__pycache__" not in p.parts]


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    bucket = sys.argv[1]
    shutil.rmtree(BUILD, ignore_errors=True)
    BUILD.mkdir()

    for function in sorted((ROOT / "src" / "functions").iterdir()):
        if function.is_dir():
            write_zip(BUILD / f"{function.name}.zip", tree(function, pattern="*.py"))
    write_zip(BUILD / "layer.zip", tree(ROOT / "src" / "common", pattern="*.py"))

    tools = [(ROOT / "scripts" / "console" / "tools_lambda.py", "app.py")]
    tools += [(p, f"scripts/{p.name}") for p in sorted((ROOT / "scripts").glob("*.py"))]
    tools += tree(ROOT / "data", "data/", "*.json") + tree(ROOT / "samples", "samples/", "*.json")
    write_zip(BUILD / "tools.zip", tools)

    for definition in (ROOT / "statemachines").glob("*.asl.json"):
        shutil.copy(definition, BUILD / definition.name)

    s3 = f"s3://{bucket}"
    template = (ROOT / "template.yaml").read_text(encoding="utf-8")
    template = re.sub(r"CodeUri: src/functions/(\w+)/", rf"CodeUri: {s3}/\1.zip", template)
    template = template.replace("ContentUri: src/common/", f"ContentUri: {s3}/layer.zip")
    template = re.sub(r"DefinitionUri: statemachines/", f"DefinitionUri: {s3}/", template)
    (BUILD / "course-registration.yaml").write_text(template, encoding="utf-8", newline="\n")

    tools_template = (ROOT / "scripts" / "console" / "tools.yaml").read_text(encoding="utf-8")
    (BUILD / "tools.yaml").write_text(tools_template.replace("__BUCKET__", bucket),
                                      encoding="utf-8", newline="\n")
    print("\n".join(sorted(p.name for p in BUILD.iterdir())))


if __name__ == "__main__":
    main()
