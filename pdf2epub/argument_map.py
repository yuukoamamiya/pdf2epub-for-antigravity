"""Source-bound notes collected during entity review and projected by translation unit."""

FIELDS = ("thesis", "voices", "concepts", "links")

PROPOSAL = """
Complete argument_map.units for each assigned source file in the target language.
Use the chapter or part as a unit. Write thesis (claim or function of non-argumentative material),
voices (author, quotations, opponent, concessions), concepts (definitions and contrasts), links
(how this passage follows or anticipates another argument). Each field is a string up to 400
characters. Only thesis is mandatory to populate. Leave unsupported details empty. Use only
assigned evidence. Do not invent positions, chapter relationships, or translations of the text.
"""
SYNTHESIS = """
Reconcile the notes for each pending file in argument_map.units. Keep other units unchanged.
Use only the provided evidence and notes to make explicit cross-chapter links in the relevant
units and summarize the book's argument and progression in argument_map.overview (1–1200
characters). Identify non-argumentative material honestly. Do not read additional book files.
"""


def template(names, previous=None, *, proposal=False):
    prior = (previous or {}).get("units", {})
    result = {"units": {name: prior.get(name, dict.fromkeys(FIELDS, "")) for name in names}}
    if not proposal:
        result["overview"] = (previous or {}).get("overview", "")
    return result


def validate_notes(notes, names, *, proposal=False):
    keys = {"units"} if proposal else {"units", "overview"}
    if not isinstance(notes, dict) or set(notes) != keys:
        raise ValueError("Missing or malformed argument_map")
    if not proposal:
        overview = notes["overview"]
        if not isinstance(overview, str) or not overview.strip() or len(overview) > 1200:
            raise ValueError("Missing or oversized argument_map overview")
    units = notes["units"]
    if not isinstance(units, dict) or set(units) != set(names):
        raise ValueError("Argument map does not match assigned files")
    for name, row in units.items():
        if (
            not isinstance(row, dict)
            or set(row) != set(FIELDS)
            or any(not isinstance(v, str) or len(v) > 400 for v in row.values())
            or not row["thesis"].strip()
        ):
            raise ValueError(f"Invalid argument map entry for {name}")


def check_output(manifest, data, accepted, enabled):
    if manifest.get("argument_map", False) != enabled:
        raise ValueError("Argument map setting changed. Rerun extract-entities")
    if not enabled:
        return
    notes = data.get("argument_map")
    validate_notes(notes, manifest["files"])
    old = (accepted or {}).get("argument_map", {}).get("units", {})
    for name in set(manifest["files"]) - set(manifest["assigned_files"]):
        if notes["units"][name] != old.get(name):
            raise ValueError(f"Unassigned argument map changed for {name}")
