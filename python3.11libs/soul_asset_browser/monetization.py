"""Compatibility API for SoulAssetLib's unrestricted local edition.

No edition settings, environment variables, asset quotas or purchase prompts.
"""
CAP = float('inf')
CAP_ENFORCED = False
UPGRADE_URL = None

def claim_cap_prompt() -> bool:
    return False

def cap_active() -> bool:
    return False

def can_add(count: int, n: int = 1) -> bool:
    return True

def tools_unlocked() -> bool:
    return True

def mark_locked(entries, is_countable) -> int:
    """Clear legacy edition flags, including stale non-countable entries."""
    for entry in entries:
        entry.locked = False
    return 0
