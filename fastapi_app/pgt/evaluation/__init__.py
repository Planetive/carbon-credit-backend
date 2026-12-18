"""Offline PGT requirement / contribution / safeguards / classification evaluation.

Not mounted on production routes. Outcomes never persist official alignment.
"""

from .activity_assessment import ActivityAssessmentEngine
from .approval import ApprovalRejected, ReviewerIdentity, approve_classification_proposal
from .classification import (
    ENGINE_VERSION,
    INCOMPLETE_ACTIVITIES,
    OFFICIAL_TERMINOLOGY_MAP,
    PRIORITY_CLASSIFIABLE,
    ClassificationEngine,
    ClassificationProposal,
    propose_classification,
)
from .engine import RequirementEvaluationEngine
from .numeric import enrich_legacy_5a1_vector_inputs, evaluate_numeric_pilot
from .pilots import PILOT_ALLOWLIST, load_pilot_definitions
from .results import (
    AlignmentStub,
    CombinedActivityResult,
    NumericPredicateResult,
    PathwayEvaluationResult,
    RequirementEvaluationResult,
)

__all__ = [
    "ActivityAssessmentEngine",
    "ApprovalRejected",
    "AlignmentStub",
    "ClassificationEngine",
    "ClassificationProposal",
    "CombinedActivityResult",
    "ENGINE_VERSION",
    "INCOMPLETE_ACTIVITIES",
    "NumericPredicateResult",
    "OFFICIAL_TERMINOLOGY_MAP",
    "PRIORITY_CLASSIFIABLE",
    "PILOT_ALLOWLIST",
    "PathwayEvaluationResult",
    "RequirementEvaluationEngine",
    "RequirementEvaluationResult",
    "ReviewerIdentity",
    "approve_classification_proposal",
    "enrich_legacy_5a1_vector_inputs",
    "evaluate_numeric_pilot",
    "load_pilot_definitions",
    "propose_classification",
]
