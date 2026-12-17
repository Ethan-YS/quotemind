"""Controlled vocabularies shared by the model prompts, retrieval and the
feedback loops.

Free text is where structured matching quietly breaks: a model that calls a
part "splined_stepped_drive_shaft" matches nothing filed under "gear_shaft",
and "MPI crack test" is not "magnetic particle inspection" to a GROUP BY.
So the two values everything downstream keys on — part family and operation
type — are chosen from a list: by the model (the prompt carries the list),
by the engineer (the UI offers the same list), and by history records (a
record outside the list is reported as a data-quality problem, not skipped).
"""

# key -> definition (the definition goes into the drawing prompt)
FAMILIES = {
    "gear_shaft": "transmission shaft carrying a spline or gear teeth (gear, pinion, drive and output shafts)",
    "motor_shaft": "plain motor or rotor shaft without spline or teeth",
    "gear": "disc-type gear wheel",
    "housing": "cast or machined housing",
    "rod": "plain rod or piston rod",
}

# key, label, canonical position in a routing, keywords (fallback classifier
# for operations that arrive without a type — older snapshots, free text)
OP_TYPES = [
    ("incoming", "Incoming material / saw cut", 10, ["saw", "receive", "incoming"]),
    ("centring", "Facing / centre holes", 15, ["centre drill", "center drill", "centre-drill", "centre hole", "centre-hole", "centring"]),
    ("turning", "CNC turning", 20, ["turn", "lathe"]),
    ("threading", "Thread cutting", 25, ["thread"]),
    ("spline_cutting", "Spline hobbing / cutting", 30, ["hob", "spline"]),
    ("milling", "Milling / keyway", 40, ["mill", "keyway", "slot"]),
    ("deburring", "Deburring", 45, ["deburr"]),
    ("heat_treatment", "Hardening / heat treatment", 50, ["harden", "quench", "carburi", "heat treat"]),
    ("stress_relief", "Stress relieving / tempering", 55, ["stress reliev", "temper"]),
    ("in_process_inspection", "In-process inspection (hardness, case depth)", 58, ["hardness", "case-depth verif", "case depth verif"]),
    ("straightening", "Straightening / runout check", 60, ["straighten"]),
    ("crack_detection", "Crack detection (MPI)", 65, ["crack", "magnetic particle", "mpi"]),
    ("grinding", "Cylindrical grinding", 70, ["grind"]),
    ("demagnetizing", "Demagnetizing / cleaning", 80, ["demagnet", "clean", "wash"]),
    ("inspection", "Final inspection", 90, ["inspect", "metrology", "cmm"]),
    ("packing", "Preservation / packing", 100, ["pack", "dispatch", "preserv"]),
    ("other", "Other (free text — not grouped)", 999, []),
]
OP_KEYS = [k for k, _, _, _ in OP_TYPES]
