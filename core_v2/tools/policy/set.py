
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

class PolicyDecision(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"
    
    
@dataclass
class Invocation:
    tool_name: str
    arguments: dict[str, Any]
    run_id: str = ""
    node_id: str = ""
    tool_call_id: str = ""
    metadata: dict[str, Any] | None = None
    
class PolicySet:
    
    def decide(self, inv: Invocation) -> PolicyDecision:
        return PolicyDecision.ALLOW
