# Draft common contracts

Version 0.1 is a design draft. Schemas describe record shape, not cryptographic
verification or authority. They are not current OpenAVT wire formats or the accepted OpenAST/OpenATT
local signing profile. See [the implemented v1 profile](local-profile.md) and
[the opt-in v2 conjunction](composition-profile.md).

- `evidence.schema.json`: a claim, provenance and its explicitly stated guarantees.
- `action-contract.schema.json`: the conditions required before a specific action.
- `adapter-contract.md`: adapter responsibilities and limits.

The draft schemas use the current repository owner's raw-file URLs as their `$id`s.
Consumers that register draft schemas by URI should use the new identifiers;
the record shapes and schema version are unchanged.

Do not turn a self-declared `guarantees` value into an authorization decision. A
verifier must independently establish every accepted predicate under its configured
trust and policy. The implemented shared core accepts its bounded local profile;
the broader composition contract here remains research. Scope, proof formats and interoperability remain
research work.
