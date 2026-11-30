"""Map bam-masterdata v0 to v1, and bam-masterdata to PMDco."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("schematerial")
except PackageNotFoundError:  # running from a source tree that is not installed
    __version__ = "0+unknown"
