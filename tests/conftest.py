import os

# Most tests exercise reading estimator markups; the drawing-engine tests switch it back on.
os.environ.setdefault("TAKEOFF_MEASURE_FROM", "markups")
os.environ.setdefault("TAKEOFF_PASSWORD", "")
