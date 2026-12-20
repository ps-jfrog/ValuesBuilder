# Helm values sizing review: customer `jfrog-platform` deployment

Reviewed 2026-12-16 against chart `jfrog-platform` 11.8.5 and the JFrog self-managed reference architecture (AWS sizing, table last updated June 2026, as transcribed in `src/jfvb/data/reference_architecture.yaml`).

## Scope and method

Reviewed files, all in `customer_values_sizing/`:

- `values-production.yaml`
- `values-curation-2xlarge-overlay.yaml`
- `replica.jsonnet`
- `persistence.jsonnet`

Two reference points were used:

1. **Reference architecture (RA).** `jfvb`'s sizing engine was run for the large, xlarge and 2xlarge tiers with Artifactory, Xray, Catalog, Workers and Federation enabled and an external ingress. It was run with the chart's own `sizing/platform-<tier>.yaml` as the baseline, using chart 11.8.5 pulled from `authenticated-charts-releases`. Where the two overlap, RA numbers win: replicas, nginx replicas and Postgres sizing.
2. **Chart preset.** `sizing/platform-2xlarge.yaml` from chart 11.8.5.

Limits of this review:

- The customer's peak RPM and concurrent connections were **not provided**, so the correct tier is not established.
- The RA node pool and RDS figures are AWS only. The customer runs on Splunk-managed Kubernetes.
- Only the customer's values files were reviewed. Nothing was rendered, and no live metrics or support bundle were examined.
- Per-service CPU and memory per pod are **not** covered by the RA. They come from the chart preset.
- The RA and the chart preset disagree on Xray replicas (see finding 2).

## Summary

| # | Finding | Severity |
|---|---|---|
| 1 | Artifactory runs 3 replicas under a 2xlarge-tuned configuration (RA 2xlarge = 6, large = 3) | High |
| 2 | Xray runs 7 replicas in us-west-2 (RA 2xlarge = 3, chart preset = 7); us-east-1 runs 3 | Medium |
| 3 | frontend, jfbus, jfmelt and rtfs replicas are not set and are probably under-scaled against Artifactory | High |
| 4 | External RDS sizing is not in the files, but it is the largest RA line item | High (unverified) |
| 5 | `access` and `metadata` tuning is commented out in `values-production.yaml` | Medium |
| 6 | Xray requests are higher than the preset, while limits equal the preset | Low / Info |
| 7 | rabbitmq memory limit is 4Gi, the preset is 10Gi | Medium |
| 8 | Pod limits exceed the RA node pool when summed | Medium |
| 9 | Catalog and JAS sizing is not aligned with the preset | Low / Info |

## Per-key diff: customer vs RA / chart 2xlarge preset

"Ref" is the `jfvb` output for 2xlarge: RA overrides on top of chart preset `platform-2xlarge`. "Customer" is the merge of `values-production.yaml` and the overlay, with replica counts from `replica.jsonnet`. 69 compared keys are identical (JVM options, Tomcat, `maxOpenConnections`, and most Artifactory memory and CPU settings). Only the differences are listed.

### Replicas

| Key | Ref (2xlarge) | Large | Customer |
|---|---|---|---|
| `artifactory.artifactory.replicaCount` | 6 | 3 | 3 (prod, both regions) |
| `artifactory.frontend.replicaCount` | 6 | 3 | not set |
| `artifactory.jfbus.replicaCount` | 6 | 3 | not set |
| `artifactory.jfmelt.replicaCount` | 6 | 3 | not set |
| `artifactory.rtfs.replicaCount` | 6 | 3 | not set (rtfs enabled) |
| `artifactory.autoscaling.maxReplicas` | 6 | n/a | not set |
| `xray.replicaCount` | 3 (RA), 7 (chart preset) | 2 | 7 in us-west-2, 3 in us-east-1 |
| `rabbitmq.replicaCount` | 3 | 3 | 3 |
| `catalog.replicaCount` | not in RA | not in RA | 2 |

### Artifactory containers

| Key | Ref | Customer | Note |
|---|---|---|---|
| `artifactory.access.resources.limits.memory` | 4Gi | 6Gi | Raised on purpose: access ran at 86 to 92% of 4Gi |
| `artifactory.jfconfig.resources.limits.memory` | 1500Mi | 2Gi | OOMKills seen at the 512Mi default |
| `artifactory.jfconfig.resources.requests.memory` | 100Mi | 600Mi | |

### Xray containers (requests)

| Key | Ref cpu / mem | Customer cpu / mem |
|---|---|---|
| `xray.server` | 180m / 500Mi | 1 / 2Gi |
| `xray.analysis` | 60m / 250Mi | 500m / 2Gi |
| `xray.persist` | 60m / 250Mi | 500m / 1Gi |
| `xray.indexer` | 300m / 1Gi (mem same) | 500m / 1Gi |
| `xray.policyenforcer` | 60m / 250Mi | 500m / 1Gi |
| `xray.sbom` | 60m / 250Mi | 500m / 1280Mi |
| `xray.reporting` | 180m / 500Mi | 500m / 1280Mi |
| `xray.curation` | 180m / 500Mi | 500m / 1Gi |
| `xray.aiscanner` | 30m / 100Mi | 250m / 512Mi |
| `xray.router` | 60m / 100Mi | 200m / 128Mi |
| `xray.observability` | 5m / 25Mi | 100m / 50Mi |
| `xray.initContainers` | 12m / 50Mi (limit cpu 250m) | 200m / 200Mi (limit cpu 1) |

Memory **limits** for server, analysis, indexer, persist and policyenforcer match the preset.

### RabbitMQ

| Key | Ref | Customer |
|---|---|---|
| `rabbitmq.resources.requests.cpu` | 200m | 1 |
| `rabbitmq.resources.requests.memory` | 2Gi | 1Gi |
| `rabbitmq.resources.limits.memory` | 10Gi | 4Gi |

### In the preset, absent from the customer files

These are not necessarily wrong. Most are not enabled, or are covered elsewhere, but each should be confirmed.

- `artifactory.access`: `tomcat.connector.maxThreads: 200`, `database.maxOpenConnections: 200` and JVM `InitialRAMPercentage=20` / `MaxRAMPercentage=60`. In `values-production.yaml` these lines are **commented out**.
- `artifactory.metadata.database.maxOpenConnections: 200`: also commented out.
- `artifactory.{apptrust,unifiedpolicy,compliance,evaluation,platformfederation}` resources and replicas: apptrust, evaluation and federation are not enabled by the customer.
- `xray.jasexposures` and `xray.jascontextual` (16Gi limits): the customer has only `xray.jas.healthcheck` set. Confirm whether JAS is in use.
- `xray.valkey.primary` (limit 24Gi) and `xray.valkey.replica.replicaCount: 3`: the overlay sets Valkey `maxmemory 18gb` with `allkeys-lru` separately.
- `xray.catalog.*` (3 replicas, 16Gi request, 32Gi limit): the customer sets the top-level `catalog` chart with 2 replicas instead.

### In the customer files, absent from the preset

82 keys: affinity and tolerations, circle of trust, metrics, otel sidecar annotations, database secrets, `rtfs.enabled`, `worker.enabled`, the S3 persistence settings (`s3-storage-v3-direct`, `maxCacheSize` 200000000000 in production), and the overlay's `[ours]` values. None of these are sizing findings.

## Findings

### 1. Artifactory replica count is inconsistent with the 2xlarge tuning

The customer's `javaOpts`, `tomcat.maxThreads: 800` and `maxOpenConnections: 200` are identical to the 2xlarge preset. That preset is for 6 replicas and the 2xlarge load criteria (about 500,000 peak RPM and 6,000 concurrent connections, cluster-wide). The customer runs 3. 3 replicas is the RA large tier. Either the load is large-tier and the 2xlarge overlay is too heavy per pod, or it is 2xlarge load on half the replicas.

Ask: what are the peak RPM and concurrent connections, and where do CPU, heap and Tomcat thread usage sit at peak?

### 2. Xray replicas: the RA and the chart preset disagree

The chart's 2xlarge preset sets `xray.replicaCount: 7`. The RA table says 3 for 2xlarge. The customer's 7 in us-west-2 matches the preset. us-east-1 runs 3. The RA only lists 2 for large and xlarge.

Ask: which source did they follow, and what drives 7 (curation volume, JAS, backlog)? Why do the two regions differ?

### 3. Aligned microservices are probably not scaled

The chart comments that frontend, jfbus, jfmelt and rtfs replicas are aligned with `artifactory.replicaCount` but must be set separately. `replica.jsonnet` sets only `artifactory.artifactory.replicaCount`, and the overlay says it leaves replicas to the customer. If nothing else sets them, they may be at the chart default of 1 in front of 3 Artifactory pods.

Verify with `helm template` on the real values, or `kubectl get deploy`/`sts`.

### 4. External database sizing not visible

`postgresql.enabled: false`, and the database secrets point to external hosts. The RA for 2xlarge is Artifactory DB 64 vCPU / 256 GiB / `max_connections` 5000 (db.m8g.16xlarge) and Xray DB 48 vCPU / 192 GiB / 2000 (db.m8g.12xlarge). For large, the Artifactory DB is 32 vCPU / 128 GiB.

With 3 Artifactory pods at `maxOpenConnections: 200` plus access, metadata and Xray connections, connection headroom needs checking against the real RDS parameter group.

Ask: RDS instance classes, `max_connections`, and CPU and connection graphs at peak.

### 5. Commented-out access and metadata tuning

The `access` and `metadata` blocks in `values-production.yaml` are commented out. The overlay says its JVM and DB tuning is "identical to the 2xlarge preset, which you already include". The overlay header also says it must not be used together with `platform-2xlarge.yaml`. Both statements cannot hold. Check the rendered manifests to see whether `access` actually receives the preset's JVM, thread and DB settings.

### 6. Xray requests above the preset

The customer raises most Xray requests 5 to 8 times the preset (for example analysis from 60m / 250Mi to 500m / 2Gi). Limits equal the preset. Roughly 9.5 vCPU and 24 GiB of Xray requests per pod, with about 100 GiB of memory limits, against an RA Xray node pool of 8 vCPU and 32 GiB (m8g.2xlarge). Higher requests are safe for scheduling stability but cost density. Request sums per pod are approximate and treat all Xray containers as one pod.

### 7. RabbitMQ memory limit

The customer's limit is 4Gi, and the preset is 10Gi. With HA quorum queues enabled (`haQuorum.enabled: true`), a 4Gi limit is a risk under backlog. The chart's `vm_memory_high_watermark.absolute = 6G` setting is above this limit if it still applies.

### 8. Pod limits versus node size

The Artifactory pod's summed container requests are about 12 vCPU and 39 GiB, and its limits are about 59 vCPU and 56 GiB, against the RA node of 16 vCPU / 64 GiB. Requests fit. CPU limits are heavily overcommitted by design, and memory limits come close to the node. With hard pod anti-affinity, one Artifactory pod per node is likely, so confirm the actual instance type on the `jfrog-general` node group.

### 9. Catalog and JAS

Catalog replicas are 2, against 3 in the preset. Its sizing is in the overlay's `catalog:` section. JAS pods have no resources set. Confirm JAS is not enabled, otherwise it is unsized.

## Questions for the customer

Ask in this order, because each group feeds the next. "How to get it" is included so the answer doesn't come back as "we don't know". For observed pressure, ask for a week of data that includes the peak.

### 1. Load (decides the tier)

| Question | Why it matters | How to get it |
|---|---|---|
| Peak requests per minute across all Artifactory pods? | RA tiers run from 6k RPM (small) to 500k (2xlarge) | Artifactory `request.log`, or their metrics (`metrics.enabled` and otel are on) |
| Peak concurrent connections or active Tomcat threads, cluster-wide? | The 2xlarge criterion is about 6,000 | Tomcat thread metrics, or `jfrt_http_connections_*` in Prometheus |
| Mix of downloads, uploads and remote-repo cache misses? | Uploads and cache misses cost far more than cached downloads | Request log or traffic dashboards |
| Artifact count, total storage size, repo count and largest repo? | Drives DB size and metadata and background-job load | Storage summary, `GET /api/storageinfo` |
| Expected growth over the next 12 months, and planned onboarding events? | Size for next year, not only today | Their roadmap |
| Which clients drive the load (CI, developers, curation, mirroring)? | Bursty and steady load size differently | Request log grouped by user agent |

### 2. Xray and Curation load

| Question | Why it matters |
|---|---|
| Artifacts indexed, and new artifacts per day? | Drives the Xray replica count and the 7-vs-3 gap |
| Curation package requests per minute and cache hit rate? | Curation is the main reason for the heavy Xray and Catalog sizing |
| Is JAS (contextual analysis, exposures) enabled? | It adds 16Gi-limit pods that are not sized in their files |
| Xray queue backlog and scan latency at peak? | Shows whether 3 or 7 replicas are actually needed |
| Why 7 replicas in us-west-2 and 3 in us-east-1? | The regions differ with no stated reason |

### 3. What runs today

| Question | Why it matters |
|---|---|
| Live replica count of every deployment (`kubectl get deploy,sts`), especially frontend, jfbus, jfmelt and rtfs? | Confirms or refutes finding 3 |
| `helm get values` for the production release, or a `helm template` | Shows what is applied, including the commented-out `access` and `metadata` tuning (finding 5) |
| Node instance types, counts and zones for the `jfrog-general` and `jfrog-compute` groups | Checks whether the pods fit (finding 8) |
| RDS instance class, `max_connections`, storage and IOPS for the Artifactory, Xray and Catalog databases | The largest RA line item, missing from their files (finding 4) |
| Is a LimitRange or ResourceQuota applied to the namespace? | The overlay comments refer to ratio caps |

### 4. Observed pressure (tells you whether it is too small or too big)

- CPU and memory use per Artifactory pod, with the CPU throttling rate. Heavy CPU limits cause throttling, which looks like slowness.
- JVM heap use and GC pause time.
- Tomcat busy threads against `maxThreads: 800`, and `acceptCount` queue use.
- DB connection pool use against `maxOpenConnections: 200`, and RDS connections against its `max_connections`.
- OOMKills and restarts in the last 90 days (the overlay mentions `jfconfig` and `access`).
- RabbitMQ memory use, since its limit is 4Gi (finding 7).
- 5xx and 503 rates, and p95 and p99 latency.

### 5. Why the configuration looks like it does

| Question | Why it matters |
|---|---|
| Which tier did they intend, and why is the overlay named `2xlarge` with 3 Artifactory replicas? | Reveals the intent behind the mismatch (finding 1) |
| What justifies each `[ours]` value in the overlay? | Their own deviations from the preset need a reason |
| Is the chart's `platform-2xlarge.yaml` also applied, given the "do not also pass it" header and the "which you already include" comment? | Resolves the contradiction (finding 5) |
| Are replica counts constrained by license or quota? | The overlay says replicas are a licensing decision |
| What are the availability goals (RTO, RPO, tolerance for losing a node or zone)? | Sets the minimum replica count regardless of load |

### 6. Scope and plans

- Are Federation, AppTrust, Distribution or Workers in use or planned?
- Is the environment AWS only? The RA node pool numbers apply directly only on AWS.
- Do they plan a load test before go-live?

### How to use the answers

1. Use the section 1 load answers to pick the tier. If the load is below the large-tier criteria, 3 Artifactory replicas may already be right, and the issue is the heavy 2xlarge per-pod overlay.
2. If section 4 shows no throttling, low thread and connection use, and no OOMKills, the sizing is adequate whatever it is labelled.
3. If thread queues, throttling or DB connection saturation appear, size up toward the RA tier for their load.

## How the numbers were produced

- `jfvb`'s `build_sizing()` was called directly for tiers large, xlarge and 2xlarge. It was called with chart baseline `jfrog-platform` 11.8.5.
- Customer values are the merge of `values-production.yaml`, `values-curation-2xlarge-overlay.yaml` and the replica counts in `replica.jsonnet`.
- Compared keys cover resources, replica counts, autoscaling, Java options, Tomcat, `maxOpenConnections` and DB configuration.
- Not covered: image tags, ingress, TLS, storage class, secrets, network policy.
