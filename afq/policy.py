"""Pre-registered research assumptions. No live-account settings."""

CAPITAL = 10_000_000
GROSS = 0.95
SINGLE = 0.4
FREEZE = 0.25
ADV = 0.001
TOP_K = 3
COST_BP = 5
FEE = 100
FORWARD_MIN = 126
STRATEGIES = ("cash", "spy", "equal", "momentum", "lightgbm", "tcn", "ensemble")
COMPARISONS = (*STRATEGIES, "linear", "moving_average", "low_vol", "random", "rolling")
TAGS = ("fold-1", "fold-2", "fold-3", "fold-4", "incremental")
PREVIOUS = "AFM-1.1-price-v2"
VERSION = "AFM-1.2-pit-v3"
# Research assumption. Leave room for gaps and fees below the 95% hard ceiling.
TARGET = 0.92
FAMILY = "AFQ-US-01"
TRIAL_BUDGET = 32
MIN_PERIODS = 5
