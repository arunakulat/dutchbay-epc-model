"""Versioned jurisdiction rule packs (#1841).

A pack holds one jurisdiction's statutory parameters as sourced, effective-dated data.
This package defines the pack file schema and its loader (#1842) and the resolver that
selects pack values by subject and valuation date (#1843). Direct-tax parameters are
consumed live by ``finance.cashflow_v14_tax.TaxConfig.from_yaml`` via
``resolve_direct_tax_from_pack`` whenever a scenario declares ``project.jurisdiction``
(#1841); non-direct-tax subjects remain scenario-sourced until later slices.
"""

from analytics.jurisdiction_packs.resolver import (
    JURISDICTION_RESOLUTION_SCHEMA_ID,
    JurisdictionRefusal,
    JurisdictionResolution,
    ProjectOverride,
    RefusalReason,
    SubjectDisposition,
    resolve,
)
from analytics.jurisdiction_packs.schema import (
    JURISDICTION_PACK_SCHEMA_ID,
    PACKS_ROOT,
    EffectiveFromBasis,
    JurisdictionPack,
    PackParameter,
    ParameterStatus,
    ParameterUnit,
    SourceCitation,
    load_pack_file,
    load_registered_pack,
)

__all__ = [
    "JURISDICTION_PACK_SCHEMA_ID",
    "JURISDICTION_RESOLUTION_SCHEMA_ID",
    "PACKS_ROOT",
    "EffectiveFromBasis",
    "JurisdictionPack",
    "JurisdictionRefusal",
    "JurisdictionResolution",
    "PackParameter",
    "ParameterStatus",
    "ParameterUnit",
    "ProjectOverride",
    "RefusalReason",
    "SourceCitation",
    "SubjectDisposition",
    "load_pack_file",
    "load_registered_pack",
    "resolve",
]
