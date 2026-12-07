from typing import Dict, List


class ArchivalChecker:
    """Return only archival candidates backed by a real source lookup.

    This project has no archive search integration configured yet. In
    particular, static example URLs must not be represented as verified assets.
    """

    def find_assets_for_topic(self, topic: str, storyboard: List[Dict]) -> List[Dict]:
        return []

    def classify_license(self, license_name: str) -> str:
        lic_upper = license_name.upper()
        if "CC0" in lic_upper or "PUBLIC DOMAIN" in lic_upper or "PD-" in lic_upper:
            return "GREEN"
        if "CC BY " in lic_upper or "CC-BY " in lic_upper:
            return "GREEN"
        if "SHAREALIKE" in lic_upper or "CC BY-SA" in lic_upper or "CC-BY-SA" in lic_upper:
            return "YELLOW"
        if "RESERVED" in lic_upper or "NON-COMMERCIAL" in lic_upper or "UNKNOWN" in lic_upper:
            return "RED"
        return "YELLOW"
