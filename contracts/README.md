# Contracts (frozen at CP0)

Every checkpoint after CP0 builds against these files. They are frozen: changing one needs a
change note in `docs/checkpoints/CP0.md` and approval from both members.

| File | What it fixes | Used by |
| --- | --- | --- |
| `api.schema.json` | Request and response bodies of every endpoint | CP2 (API), CP3 (smoke test), CP5 (simulator) |
| `log_event.schema.json` | Every log event the system emits | CP2, CP4 (Logstash, Kibana), CP5 (monitor) |
| `policy.schema.json` | `policy/policy.yaml` | CP2 (hot reload), CP4 (ConfigMap), CP5 (promotion) |
| `features.json` | Model inputs, their order and reason codes | CP1 (training), CP2 (serving), CP5 (drift) |
| `bundle_metadata.schema.json`, `bundle.md` | Model bundle layout and pointer files | CP1, CP2, CP5 |
| `image.md` | What the container must expose | CP2 (Dockerfile), CP3 (placeholder, manifests) |
| `examples/` | Valid and invalid payloads; `tests/contracts` checks all of them | Everyone |

## Decision semantics

These rules are part of the contract, so the API, the tests and the report all describe the same behaviour.

1. **Model outcome:** `p >= decline` gives decline; `p >= review` gives review; otherwise approve.
   The thresholds come from the active policy.
2. **Rules:** a payee on the blocklist gives decline with `rule_hit = "BLOCKLIST"`. An amount strictly
   above `hard_limits[type]` gives at least review with `rule_hit = "HARD_LIMIT_<TYPE>"`.
   Blocklist wins when both match.
3. **Final decision:** the stricter of the rule outcome and the model outcome
   (approve < review < decline). The model still scores, and its reasons are still returned,
   when a rule fires.
4. **Reasons:** the up to 3 features with the largest positive TreeSHAP contribution, largest
   first, mapped to `reason_code` from `features.json`. Features that lower risk are never reasons.
5. **Shadow:** if a challenger is loaded, it scores the same features after the response is sent.
   Its result goes only to a `shadow` log event and never changes the decision.

## Privacy rules for logs

`name_orig`, `name_dest`, `payee`, API keys and `Authorization` values never appear in a log event.
The schema rejects them. A blocklist hit is logged by rule id only.
