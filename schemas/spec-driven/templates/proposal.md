## Why

<!-- Explain the motivation for this change. What problem does this solve? Why now? -->

## What Changes

<!-- Describe what will change. Be specific about new capabilities, modifications, or removals. -->

## Capabilities

### New Capabilities
<!-- Capabilities being introduced. Replace <name> with kebab-case identifier (e.g., user-auth, data-export, api-rate-limiting). Each creates specs/<name>/spec.md -->
- `<name>`: <brief description of what this capability covers>

### Modified Capabilities
<!-- Existing capabilities whose REQUIREMENTS are changing (not just implementation).
     Only list here if spec-level behavior changes. Each needs a delta spec file.
     Use existing capability spec names from spec/changes/*/specs/ and spec/archive/*/specs/
     (there is NO spec/specs/ directory). Leave empty if no requirement changes. -->
- `<existing-name>`: <what requirement is changing>

## Impact

<!-- Affected code, APIs, dependencies, systems -->

## Docs Impact

<!-- Declare how this change affects human-facing docs (mechanically checked at promotion, docs-impact-declaration).
     impacted_docs: paths under docs/help/ (project-root-relative, e.g. docs/help/guides/xx.md)
     knowledge_pages: paths under spec/knowledge/ (project-root-relative)
     no_impact: reason string. This is an explicit obligation — including declaring NO impact:
     at least one of the two path arrays must be non-empty, or no_impact must carry a non-empty
     reason. All three empty (or a missing block) blocks promotion lint.
     Capability→help-doc mapping reference: spec/knowledge/domains/docs-help/docs-map.md -->

```yaml
impacted_docs: []        # 受影响的 docs/help/ 相对路径（如 guides/07-governance-safeguards.md）
knowledge_pages: []      # 受影响的 spec/knowledge/ 相对路径
no_impact: <理由>        # 与前两项至少一项并存；两者皆空时必须给出非空理由
```

