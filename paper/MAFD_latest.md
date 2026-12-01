<!-- Text snapshot of the Word manuscript (MAFD_v2_clean.docx, December 1, 2026) for diffs and search. The Word file is the source of truth; regenerate with: pandoc MAFD_v2_clean.docx -t gfm --wrap=none -o paper/MAFD_latest.md -->

**MAFD: A Two-Layer Multi-Agent System for Electrical Grid Fault Detection and Diagnosis**

Faculty of Engineering and Computing

University of Technology, Jamaica

**Abstract**

> Fault detection in electrical grids requires reliable anomaly identification across sensor streams, fault classification into actionable categories, and diagnostic outputs grounded in operational procedures. This paper presents MAFD, a two-layer multi-agent system that provides all three. In the first layer, an Isolation Forest anomaly trigger activates a Random Forest classifier that predicts fault type, category, and location across eight fault classes. The second layer is a LangGraph ReAct agent that retrieves standard operating procedures from a ChromaDB vector store with self-hosted embeddings, performs root cause analysis and severity classification, and cites the procedures it draws on. A coordination agent restricts large language model inference to high-confidence fault events. On the IEEE 13-bus feeder (2,353 validation events), the Isolation Forest achieved an F1 score of 0.9459 and an area under the precision-recall curve of 0.9868, ahead of One-Class Support Vector Machine (0.7583) and Local Outlier Factor (0.7894), and reached a recall of 1.000 on the 34-bus feeder. Random Forest and XGBoost both achieved 88.18% accuracy across eight fault types. Across 24 diagnostic scenarios and four runs, the matching fault-type procedure was retrieved in every scenario, reached a mean faithfulness of 0.9465, and named the correct fault class in 79.2% of tickets, with most errors among open-conductor faults. Detection takes 43.9 ms mean, and a diagnostic plan takes approximately 5.5 seconds mean via measured large language model reasoning or under 110 ms in local heuristic mode, against approximately 20 minutes manually. Self-hosted embeddings and the heuristic fallback allow fully offline operation.
>
> **Keywords:** multi-agent systems, fault detection, power distribution networks, Isolation Forest, Random Forest, retrieval-augmented generation, industrial AI, large language models, Caribbean energy infrastructure

**1. Introduction**

Electrical grid reliability is a safety-critical problem. When faults go undetected or are diagnosed too slowly, consequences range from economic disruption to public safety incidents. Traditional approaches rely on threshold-based alerting or domain-expert inspection. Both scale poorly as sensor density grows and operational complexity increases. Jamaica Public Service, the regional utility partner for this work, reported an average fault restoration time of 2.03 hours in 2018, up from 1.83 hours in 2014, reflecting the compounding costs of diagnostic delays, physical repair, and switching operations at distribution scale \[19\]. The Caribbean context makes these challenges harder: regional utilities face high-impact weather events that trigger concurrent, geographically distributed faults under degraded sensor conditions. The detection and diagnostic system must function under exactly the kind of adversarial data quality that challenges conventional approaches most.

Machine learning and large language models (LLMs) offer a path forward. Lee et al. frame Industrial AI as the convergence of machine learning, cyber-physical systems, and operational technologies, and argue that modular, full-stack deployment is what separates meaningful productivity improvement from academic exercise \[1\]. That framing describes the design objective of this work: a modular, event-driven architecture in which detection, classification, and reasoning are distinct responsibilities that each do their job well.

The gap this work addresses is the distance between detection and diagnosis. Anomaly detectors produce scores or binary flags. They do not tell an operator what kind of fault occurred, where it is, or what to do about it. Supervised classifiers predict labels but do not generate the procedure-grounded reasoning operators need under time pressure. The question is whether a single deployable system can bridge that gap without sacrificing either detection sensitivity or diagnostic interpretability.

This paper makes a system contribution: a deployed, containerized, and empirically evaluated two-layer multi-agent architecture for distribution network fault detection and diagnosis, not a standalone algorithm or methodology survey. The contribution is at the integration and deployment layer. The architecture coordinates three independently established components: an Isolation Forest anomaly trigger, a supervised Random Forest classifier, and a LangGraph Reasoning and Acting (ReAct) reasoning agent, operating within a single event-driven pipeline that satisfies four simultaneous operational requirements, namely detection accuracy under noisy sensor conditions, multi-class fault interpretability, diagnostic traceability to standard operating procedures (SOPs), and full offline operation under data sovereignty constraints. These requirements are not incidental to the Caribbean utility deployment context. They are structural constraints that eliminate entire classes of existing approaches and motivate the specific architecture described. The system is named MAFD. The first layer is a sequential detection engine with two sub-components: an Isolation Forest \[2\]\[3\] trained unsupervised on normal operating data that scores per-feeder event rows continuously, and a supervised Random Forest classifier that activates on confirmed fault events to predict fault type, fault category (bolted short circuit, impedance fault, open conductor), and estimated fault location in kilometers. The eight fault types are single line-to-ground (SLG), line-to-line (LL), double line-to-ground (LLG), three-phase (LLL), three-phase-to-ground (LLLG), and open-conductor faults on one, two, or three phases (OPEN_1PH, OPEN_2PH, OPEN_3PH). The second layer is a LangGraph ReAct reasoning agent \[4\] that transforms detection output into a Pydantic-validated FaultTicket with root cause analysis, severity classification, and cited SOP recommendations. A coordination agent between the layers gates LLM inference to high-confidence fault events. Layer 2 is evaluated on 24 diagnostic scenarios for retrieval quality, faithfulness of the generated claims, and fault-type accuracy of the generated tickets.

The system was developed in the AI and Power Laboratories at the University of Technology, Jamaica, in partnership with a regional Caribbean power distribution utility. It runs as an event-driven Kafka pipeline with five consumer groups and is containerized for reproducible deployment.

The paper is organized as follows. Section 2 reviews related work. Section 3 describes the architecture. Section 4 describes the experimental setup in full detail. Section 5 presents results. Section 6 discusses implications, limitations, and future work. Section 7 concludes.

**2. Related Work**

**2.1 Fault Detection and Classification in Electrical Grid Systems**

Fault detection in distribution infrastructure has been studied across signal processing, statistical, and machine learning (ML) frameworks for decades. Threshold monitoring and expert-defined fault signatures remain operationally common but are brittle under novel fault conditions and expensive to maintain as infrastructure evolves. Fault Detection, Isolation, and Service Restoration (FDIR) has become a fundamental task of distribution automation, with the transition from manual to automated FDIR representing one of the most impactful operational improvements available to modern utilities \[20\].

ML has advanced detection substantially. Yu et al. showed that wavelet-based deep neural networks achieve strong fault detection performance in microgrid environments, establishing a clear benchmark for deep learning applied to distribution network fault detection \[15\]. Unsupervised methods are especially relevant in operational settings where labeled fault data is not available at the volume and variety needed to train supervised classifiers on real events.

Isolation Forest, introduced by Liu, Ting, and Zhou and extended in their journal formulation \[2\]\[3\], is well suited to industrial anomaly detection. It makes no distributional assumptions, scales efficiently to high-dimensional feature spaces, and requires no labeled anomaly examples. The algorithm isolates anomalies by measuring how few random partitions are needed to separate a point from the bulk of the data, producing low-latency anomaly scoring well matched to streaming sensor applications.

For supervised fault classification, probabilistic and ensemble methods have been applied across grid fault diagnosis contexts. Hanif et al. proposed a continuous Bayesian network framework with causal inference for fault diagnosis, demonstrating structured probabilistic reasoning as a path to root cause attribution \[16\]. Wu et al. applied D-S evidence theory combined with Bayesian networks to distribution network fault classification with strong multi-class results \[5\]. Castelletti et al. extended Bayesian causal learning to unsupervised fault diagnosis in distributed energy systems \[6\]. Mansour, Wahab, and Soliman applied Bayesian network diagnosis to large power station and transmission line fault scenarios \[7\], and Zhao, Wang, and Golay adapted this approach to nuclear power plant asset monitoring \[8\], establishing a body of evidence for probabilistic reasoning in high-stakes grid environments. Gradient boosted tree models, particularly XGBoost \[24\], are used in this evaluation as a supervised classifier baseline alongside Random Forest. The present work extends this body of evidence by combining an unsupervised Isolation Forest trigger with a supervised Random Forest classifier in a sequential pipeline, targeting both detection sensitivity and fault type interpretability within a single detection layer.

The fault detection literature reviewed above addresses Layer 1 of the MAFD architecture. The multi-agent systems literature reviewed below addresses the broader coordination framework in which that detection layer operates.

**2.2 Multi-Agent Systems for Smart Grid Applications**

Multi-agent systems (MASs) are well suited to decentralized, distributed monitoring problems where no single agent can hold all necessary domain knowledge or sensor coverage. Wooldridge establishes the foundational theoretical basis for MAS design, with the core principles of agent autonomy, social ability, and proactiveness directly applicable to architecture decisions in complex systems \[9\]. In smart grid applications, Binyamin and Ben Slama established a foundational framework for MAS-based resource allocation and scheduling \[10\]. Izmirlioglu et al. surveyed MAS applications across smart grid domains, documenting the breadth of agent designs applied to detection, control, and optimization tasks \[11\]. Related work on multi-agent approaches to photovoltaic dispatch \[12\] and hybrid overcurrent protection \[13\] shows MAS applicability across distributed energy resource management contexts with operational characteristics similar to the distribution networks addressed here.

LLM-powered agents in power grid contexts represent an active development direction in the MAS-for-grid literature. Zhang et al. introduced Grid-Agent, an LLM-powered multi-agent system for power grid control and violation detection, demonstrating that LLM reasoning agents can produce effective operational decisions in grid contexts \[17\]. MAFD shares that framing but differs in scope: Grid-Agent addresses control and violation remediation, while MAFD focuses on fault detection, classification, and SOP-grounded diagnostic reasoning for operator decision support.

The present work extends the MAS-for-grid literature by incorporating an LLM reasoning layer with retrieval-augmented generation as the diagnostic back-end. Where existing MAS architectures route detection outputs to optimization solvers or probabilistic classifiers, MAFD routes them to a reasoning agent that generates operator-facing diagnostic outputs grounded in retrieved procedural documentation with traceable citations. The retrieval-augmented generation component is reviewed below.

**2.3 Retrieval-Augmented Generation in Operational and Industrial Contexts**

Lewis et al. formalized Retrieval-Augmented Generation (RAG) as a method for grounding language model outputs in retrieved documents, reducing hallucination and enabling knowledge-intensive tasks that exceed parametric model memory \[14\]. The ReAct framework from Yao et al. extended this by showing that LLMs can interleave reasoning traces with tool-use actions, producing more reliable and interpretable agent behavior than generation alone \[4\]. Together these two contributions form the theoretical and practical foundation for the Layer 2 reasoning agent in MAFD.

In industrial maintenance and reliability contexts, RAG has been applied to failure mode and effects analysis (FMEA). Bahr et al. demonstrated that knowledge-graph-enhanced RAG improves diagnostic consistency and traceability in industrial FMEA workflows \[18\]. The SOP retrieval use case in MAFD is directly analogous. Operators in regulated utility environments must be able to point to the specific document and section that supports a recommended action. A language model generating recommendations from parametric memory cannot satisfy that requirement. A RAG-based agent retrieving from an auditable, version-controlled SOP corpus can.

One constraint the existing literature does not address directly is data sovereignty. Grid operational data must not leave utility premises. Commercial embedding application programming interfaces (APIs) are therefore not viable for production deployment. MAFD uses the BAAI/bge-small-en-v1.5 sentence-transformer model \[22\], part of the BAAI General Embedding family which includes both Chinese and multilingual English models, a 384-dimensional open-source model that runs offline on CPU and requires no external API, eliminating any external dependency for the retrieval component. To the best of the authors' knowledge this is not a pattern that has been demonstrated in the MAS-for-grid literature, and it is a prerequisite for real deployment in a regulated utility environment, not a design preference.

**3. System Architecture**

MAFD is an event-driven multi-agent pipeline organized into two detection sub-components, a coordination agent, and an LLM reasoning agent. Figure 1 illustrates the component architecture. Figure 2 illustrates the Kafka event pipeline connecting all components. The architecture adheres to a strict detection-as-trigger principle throughout: the LLM reasoning agent never scores sensor signals. It is activated exclusively by the anomaly event produced by Layer 1.

*[Fig. 1: figure files are kept with the manuscript, not in the repo]*

Fig. 1. Two-layer MAFD fault detection and diagnosis architecture, showing the sequential detection engine (Isolation Forest anomaly trigger followed by Random Forest fault classifier), coordination agent with confidence-based escalation policy, and LLM reasoning agent with SOP retrieval and Pydantic-validated FaultTicket output.

*[Fig. 2: figure files are kept with the manuscript, not in the repo]*

Fig. 2. Event-driven Kafka pipeline with five independent consumer groups: detection, streaming, coordinator, notification, and persistence. Dead-letter queues on each topic route handler failures out of the main stream without blocking it. The dashed feature extraction worker is not yet built; the evaluated system replays pre-reduced event rows onto feeder.events.

**3.1 Signal Ingestion and Feature Extraction**

Raw three-phase sensor data is produced per bus at each monitored node and published to the raw.signals Kafka topic, partitioned by bus identifier to guarantee per-bus ordering. The raw per-bus signal vector at time t is:

*s<sub>b</sub>(t) =* \[*v<sub>a</sub>(t), v<sub>b</sub>(t), v<sub>c</sub>(t), i<sub>a</sub>(t), i<sub>b</sub>(t), i<sub>c</sub>(t)*\]*<sup>T</sup>*

‬

In the current implementation a simulation producer replays testbed-format data, and pre-reduced event rows are replayed directly onto feeder.events because the Kafka worker that connects the feature extraction bridge to the pipeline is not yet built (Section 6.4). In production, this producer would be a read-only tap into a utility supervisory control and data acquisition (SCADA) historian or a Distributed Network Protocol 3 (DNP3) or Inter-Control Center Communications Protocol (ICCP) gateway.

The feature extraction bridge is designed to consume raw.signals, buffer per-bus samples in a rolling window, and reduce each window to a per-bus feature vector using a 1-cycle discrete Fourier transform (DFT) based phasor estimator and the Fortescue symmetrical component transform. Let V<sub>a</sub>(t), V<sub>b</sub>(t), V<sub>c</sub>(t) denote the three-phase voltage waveforms and I<sub>a</sub>(t), I<sub>b</sub>(t), I<sub>c</sub>(t) the corresponding current waveforms at a monitored bus. The symmetrical component transform decomposes these into positive-sequence (subscript 1), negative-sequence (subscript 2), and zero-sequence (subscript 0) components via:

\[V<sub>0</sub>, V<sub>1</sub>, V<sub>2</sub>\]<sup>T</sup> = (1/3) · A · \[V<sub>a</sub>, V<sub>b</sub>, V<sub>c</sub>\]<sup>T</sup>

where A is the symmetrical component transformation matrix with entries defined by the primitive cube root of unity α = e <sup>(j2π/3)</sup>, such that row k of A carries entries \[1, α<sup>k</sup>, α<sup>2k</sup>\]. The same transform is applied independently to the current phasors.

For each monitored bus b, the reduction produces a six-element feature vector:

x<sub>b</sub> = \[min_V<sub>a</sub>\_pu, max_I<sub>a</sub>, max(\|I<sub>0</sub>\|/\|I<sub>1</sub>\|), max(\|I<sub>2</sub>\|/\|I<sub>1</sub>\|), mean_V<sub>unb</sub>, recovery_V<sub>a</sub>\]

where min_V<sub>a</sub>\_pu is the minimum per-unit phase voltage magnitude during the fault window (capturing voltage sag depth), max_I<sub>a</sub> is the peak phase current magnitude (capturing current surge), max(\|I<sub>0</sub>\|/\|I<sub>1</sub>\|) is the peak zero-sequence to positive-sequence current ratio (ground fault indicator), max(\|I<sub>2</sub>\|/\|I<sub>1</sub>\|) is the peak negative-sequence to positive-sequence current ratio (phase unbalance indicator), mean_V<sub>unb</sub> is the mean three-phase voltage unbalance percentage, and recovery_V<sub>a</sub> is the per-unit voltage magnitude at the end of the observation window (post-fault recovery). Sequence ratios are clamped to zero for buses where \|I<sub>1</sub>\| falls below a low-current guard threshold to prevent division by near-zero values on de-energized or islanded buses.

The complete per-feeder event row is the concatenation of per-bus vectors across all monitored buses:

X = \[x<sub>b1</sub>, x <sub>b2</sub>, ..., x <sub>bn</sub>\] ∈ R<sup>6N</sup>.

On the IEEE 13-bus feeder with N=5 monitored buses, X ∈ R<sup>30</sup>. On the IEEE 34-bus feeder with N=7, X ∈ R<sup>42</sup>. This feature representation encodes the physical signature of each fault class directly in the sequence component space: ground-involved faults (SLG, LLG, LLLG) produce elevated \|I<sub>0</sub>\|/\|I<sub>1</sub>\|; unbalanced phase faults (SLG, LL, LLG) produce elevated \|I<sub>2</sub>\|/\|I<sub>1</sub>\|; balanced three-phase faults (LLL, LLLG) produce near-zero sequence ratios with deep min_V<sub>a</sub>\_pu and high max_I<sub>a</sub>. De-energized and islanded buses produce zero-valued entries under the low-current guard, ensuring non-finite values never propagate to the ML models.

**3.2 Layer 1: Detection Engine**

Layer 1 is a sequential two-component detection engine consuming the feeder.events topic. Both components operate on the same per-feeder event row in sequence.

*3.2.1 Isolation Forest Anomaly Trigger.*

The primary detection component is an Isolation Forest \[2\]\[3\] trained unsupervised on normal operating event rows. The model scores each incoming event row as normal or anomalous. Isolation Forest is appropriate because no labeled fault examples are required for training, it handles high-dimensional per-bus feature rows efficiently, and its continuous anomaly score maps naturally to low, moderate, and high severity tiers for operator routing. When a fault is confirmed, the second sub-component activates.

*3.2.2 Random Forest Fault Classifier.*

The supervised Random Forest classifier activates on the same event row when the Isolation Forest flags a fault. It predicts three outputs: fault type (SLG, LL, LLG, LLL, LLLG, OPEN_1PH, OPEN_2PH, or OPEN_3PH), fault category (bolted short circuit, impedance fault, or open conductor), and estimated fault location in kilometers via a separate Random Forest regressor trained on the same feature space.

Separating detection from classification is an explicit design choice. The Isolation Forest is trained unsupervised and transfers across feeders because fault normality is physics-grounded: deep voltage sag, elevated current, and sequence ratio disturbance are signatures of electrical faults regardless of network topology. The Random Forest classifier is trained supervised on labeled testbed data and is currently feeder-specific in its column schema. However, the underlying feature representation is built from symmetrical component physics rather than topology-specific encoding, which means the six-feature-per-bus schema applies to any feeder from which three-phase waveform data can be collected. Cross-feeder transfer requires retraining on labeled fault data for the target feeder, not redesigning the feature set. This is an engineering task, not an architectural constraint.

Layer 1 publishes one anomalies.detected event per confirmed fault, carrying the incident identifier, feeder identifier, detection verdict (fault flag, anomaly score, severity), the classification outputs (fault type, category, location), and the top-disturbed buses ranked by voltage sag depth with their per-bus signature features.

**3.3 Coordination Agent**

The coordination agent applies a confidence-based escalation policy to incoming anomalies.detected events before invoking Layer 2. Low-confidence single-method detections are logged but held. High-confidence detections, events with attached classification labels, and multi-signal co-detections are escalated immediately. The coordination agent assembles the detection verdict, classification outputs, top-disturbed bus signatures, and feeder context into a structured payload for the Layer 2 reasoning agent. This gating concentrates LLM inference on well-characterized fault events, keeping the architecture economically viable at operational scale.

**3.4 Layer 2: LLM Reasoning Agent**

Layer 2 is a LangGraph ReAct reasoning agent \[4\] connected to an Azure OpenAI gpt-5.4-mini endpoint, with a local heuristic fallback that activates when the cloud endpoint is unavailable or a configurable per-process budget is exhausted. The gpt-5.4-mini deployment was used for both FaultTicket generation and as the LLM judge in the Layer 2 faithfulness evaluation reported in Section 5.8.

*3.4.1 SOP Retrieval.*

The agent's single tool is kb_retrieve, which queries a ChromaDB vector store of grid operations SOPs. Documents are embedded using BAAI/bge-small-en-v1.5 \[22\], a 384-dimensional open-source sentence-transformer model that runs offline on CPU and requires no external API. Self-hosted embeddings mean grid operational data, including the SOP documents themselves, never leaves utility premises. This is a hard requirement in regulated utility environments operating under IEC 62443-style operational technology (OT) and information technology (IT) isolation requirements, not a design preference. The SOP corpus comprises 12 documents in three groups. Four operational SOPs cover feeder overload thermal protection, feeder relay miscoordination, transformer overcurrent protection, and suspected theft-related overload. Six fault-type SOPs cover single line-to-ground, phase-to-phase, double line-to-ground, balanced three-phase, open-conductor and single-phasing, and high-impedance fault response. Two restoration SOPs cover fault location, isolation, and service restoration, and recloser operation and lockout. The four operational SOPs include a fault signature identification section with I<sub>0</sub>/I<sub>1</sub>, I<sub>2</sub>/I<sub>1</sub>, min_V<sub>a</sub>, and max_I<sub>a</sub> thresholds for each fault class, and the six fault-type SOPs describe the electrical signature of their fault class, for example near-zero sequence ratios with a deep balanced voltage sag for three-phase faults. These sections let the reasoning agent ground fault type inference in retrieved document content rather than only in system prompt rules. All 12 SOPs were written for this work from standard protection practice and are reference documents, not approved utility procedures. Retrieval uses cosine similarity over embedded document chunks.

*3.4.2 Root Cause Analysis.*

The agent reasons over the coordination payload, including the classifier's fault type and category predictions, the per-bus feature signatures, and retrieved SOP content, to generate a structured root cause hypothesis. The I0/I1 and I2/I1 ratios carry direct physical interpretation as described in Section 3.1. The agent uses these alongside the classifier label when formulating the hypothesis, and falls back to signature-driven inference when the classifier label is absent or low-confidence.

*3.4.3 Severity Classification.*

The agent classifies fault severity using anomaly score magnitude from Layer 1, the identified fault type and category, and severity guidance in the retrieved SOP content. Severity classification determines response priority and operator notification routing.

*3.4.4 Reasoning Summary with Citations.*

The agent produces a natural language reasoning summary for direct operator consumption. Every substantive claim is cited to a specific retrieved SOP document and section, maintaining an unbroken chain of traceability from operator-facing output back to authoritative procedural source material. This traceability is what makes the output auditable in regulated utility environments. Lewis et al. identified provenance-tracking as a core advantage of the RAG framework \[14\], and the utility deployment context makes that advantage operationally concrete.

It is important to clarify the scope of Layer 2 outputs. MAFD produces diagnostic action plans for human operator review, not automated switching commands. The FaultTicket is a decision support artifact: the operator reviews the root cause hypothesis, severity classification, and SOP-cited recommended actions, then applies professional judgment before initiating any physical switching or isolation operation on the distribution network. The human operator remains the sole execution authority. Power flow validation of generated switching plans against AC network equations, using solver-grounded execution environments such as OpenDSS, is identified as a future architecture extension in Section 6.5.

*3.4.5 Local Heuristic Fallback.*

When the cloud LLM endpoint is unconfigured or the per-process budget is exhausted, the system returns a locally constructed FaultTicket without any LLM call. The fallback uses the classifier's fault type label when available, and falls back to signature heuristics when it is not: I0/I1 elevation for ground faults, I2/I1 for unbalanced faults, deep balanced sag for three-phase events. It performs a direct ChromaDB retrieval for SOP citation. The result is a structurally complete FaultTicket that passes downstream Pydantic validation. This is a designed capability, not a degraded state. Systems that fail open under connectivity loss are not deployable in utility OT environments. MAFD does not fail open.

*3.4.6 LangGraph State Specification.*

The Layer 2 reasoning agent is implemented as a LangGraph stateful graph with the following formal state structure. The state object carries seven typed fields: messages (list, the accumulated reasoning trace), fault_state (dict, the coordination payload from Layer 1 containing fault flag, anomaly score, severity, classification outputs, and top-disturbed bus signatures), retrieved_sops (list, the document chunks returned by kb_retrieve), sop_citations (list, the structured citation records attached to the final ticket), root_cause (str, the synthesized root cause narrative), severity (StrEnum, the classified severity level with tolerant coercion), and retry_count (int, the number of retrieval iterations completed in the current reasoning loop).

The state transition logic follows three conditional edges. From the entry node, the agent evaluates the fault_state payload and issues an initial kb_retrieve tool call. If the retrieved SOP content is insufficient to support a root cause hypothesis, the retry_count is incremented and a refined retrieval query is issued. The maximum retry bound is three iterations, after which the agent commits to a best-available hypothesis. If retry_count exceeds the bound or if the Azure OpenAI endpoint returns an error, the state transitions to the local heuristic fallback exit, which populates root_cause and sop_citations from the heuristic path described in Section 3.4.5. On successful hypothesis formation within the retry bound, the state transitions to the ticket generation node, which assembles the complete FaultTicket and validates it against the Pydantic schema before returning.

**3.5 Output Schema and Event-Driven Pipeline**

The FaultTicket is validated by Pydantic at the coordinator service boundary before publication to the faulttickets Kafka topic. Pydantic schema validation extends to all Kafka topic boundaries: RawSignal, FeederEvent, AnomalyEvent, and FaultTicketEvent schemas are enforced at ingress for every topic, ensuring malformed messages are rejected before reaching any processing logic rather than failing silently downstream. The FaultTicket schema carries ticket identifier, feeder context, fault type, severity, diagnostic status, natural language summary, root cause narrative, recommended actions, evidence windows with timestamps, and SOP citations with source document identifiers and section references.

The full system runs as an event-driven Kafka pipeline with five independent consumer groups: detection, streaming, coordinator, notification, and persistence. Every topic carries a dead-letter queue so handler failures route bad messages out of the main stream without blocking it. To prevent ML inference from starving the streaming consumer groups, the detection pipeline runs on a dedicated ProcessPoolExecutor that isolates sklearn CPU-bound scoring from the librdkafka blocking calls, which run on a separate ThreadPoolExecutor. Models are pre-warmed at startup to eliminate per-event cold-start latency. The raw.signals topic uses a dedicated fast-path batch consumer with timed auto-commit, measured at 5.1 readings per second through the server-sent events (SSE) interface with zero dropped seconds during a 24-second sustained event burst. The persistence service writes validated FaultTicket records to a Postgres database via SQLAlchemy asynchronous object-relational mapping (ORM) with Alembic-managed migrations. The system is packaged as a self-bootstrapping Docker container that waits for infrastructure readiness, runs migrations, builds the ChromaDB knowledge base from the SOP corpus, and starts the FastAPI application with all consumer groups as background workers.

The operator-facing dashboard is a React 19 single-page application built with Tailwind v4, shadcn/Radix components, TanStack Query for server state, and Zustand for client state. The primary view is a full-bleed offline Jamaica basemap rendered from self-hosted PMTiles, with parish boundary overlays, IEEE 13 feeder topology, and bus location markers. All map assets are served locally with no external content delivery network (CDN) or tile server dependency, extending the data sovereignty boundary to cover the entire operator-facing layer.

**4. Experimental Setup**

**4.1 Testbed Data**

MAFD was evaluated on two IEEE standard distribution network testbeds: the IEEE 13-bus and IEEE 34-bus feeders. Both are widely used standard test systems in distribution network analysis, providing a common benchmark for reproducible evaluation of fault detection and classification methods.

The IEEE 13-bus testbed dataset comprises 1,836 labeled fault event rows spanning five monitored buses (b650, b632, b671, b684, b675), producing 30 features per event row (five buses, six features each). The class distribution covers eight fault types: SLG (432 rows), LL (432), LLG (432), LLL (144), LLLG (144), OPEN_1PH (108), OPEN_2PH (108), and OPEN_3PH (36). Three fault categories are represented: SHORT_ZF, short circuits through fault impedance (1,188 rows); SHORT_BOLTED, bolted short circuits (396); and OPEN, open conductors (252). The 13-bus dataset is the primary evaluation set for all Layer 1 classification experiments.

The IEEE 34-bus testbed dataset comprises 21,120 fault event rows spanning seven monitored buses, producing 42 features per event row. This dataset was used for cross-feeder Isolation Forest validation only, as the 34-bus export contains insufficient OPEN fault examples (three, three, and one rows respectively for OPEN_1PH, OPEN_2PH, and OPEN_3PH) to support reliable supervised classification evaluation.

**4.2 Training and Validation Set Construction**

The Isolation Forest requires normal operating data for unsupervised training, which the testbed fault exports do not contain. Normal event rows were generated synthetically from the testbed data using a correlated multivariate sampling procedure that estimates per-bus normal operating envelopes from the calm tails of the fault feature distributions. The sampling uses a Cholesky-factored multivariate normal distribution with correlation structure estimated from the least-disturbed 30% of fault rows and shrinkage toward the identity matrix at a rate of 0.10 to ensure positive definiteness.

For the 13-bus feeder, 4,000 synthetic normal event rows were generated with random seed 42 for training. A held-out validation set of 2,353 events was generated with a different random seed (99) using a 15% real fault injection ratio, producing 2,000 synthetic normal rows and 353 real fault rows sampled without replacement from the 13-bus testbed. The use of different random seeds for training and validation generation ensures that validation normal rows are not members of the training set, producing a held-out evaluation under realistic conditions.

For the 34-bus feeder, the same procedure was applied: 4,000 synthetic normal rows for training (seed 42) and a 2,353-event mixed validation set (seed 99, 15% fault ratio) using the 34-bus testbed as the fault source.

**4.3 Evaluation Methodology**

*Isolation Forest detection* was evaluated on both validation sets using precision, recall, F1 score, false alarm rate (FAR), and area under the precision-recall curve (AUPRC). Ground-truth labels were derived directly from the fault injection records (NO_FAULT vs. any fault type label). Contamination parameter was set to 0.01, n_estimators to 200, and random_state to 42 across both feeders. Three baseline unsupervised detectors were evaluated under identical conditions on the 13-bus validation set: One-Class Support Vector Machine (SVM) (radial basis function kernel, nu=0.01, trained on a subset of 800 normal rows due to the quadratic computational scaling of the SVM kernel optimization, with StandardScaler preprocessing) and Local Outlier Factor (n_neighbors=20, novelty=True, contamination=0.01, trained on 2,000 normal rows).

*Random Forest classification* was evaluated using five-fold stratified cross-validation on the 13-bus labeled fault dataset (n=1,836). Separate classifiers were trained for fault type (eight-class), fault category (three-class), and fault location (regression). All classifiers used n_estimators=200 and random_state=42. Location regression was evaluated using mean absolute error (MAE) and root mean square error (RMSE). The 34-bus dataset was excluded from supervised classification evaluation due to the severe OPEN class imbalance noted in Section 4.1.

*Random Forest classification* was additionally compared against XGBoost (XGBClassifier, n_estimators=200, random_state=42, multi-class log-loss objective) using identical five-fold stratified cross-validation on the 13-bus labeled fault dataset. XGBoost was evaluated on fault type classification, fault category classification, and fault location regression under the same conditions as the Random Forest. Label encoding was applied to convert string class labels to integer indices for XGBoost ingestion, with inverse transformation applied to restore string labels for metric computation.

*Pipeline latency* was measured by running the full ML detection pipeline (Isolation Forest scoring followed by Random Forest classification) on 200 fault event rows from the 13-bus labeled dataset, recording wall-clock time per event and reporting the mean and the 95th and 99th percentiles (p95 and p99). Local heuristic ticket generation, including the ChromaDB kb_retrieve call, was timed separately on the same 200 events. LLM path latency was measured directly on a sample of 50 diagnosed events drawn from the first 183 events escalated to the Azure OpenAI gpt-5.4-mini endpoint, with one warm-up call discarded. The LLM path sample is sequential and rate-limited, reflecting the operational constraint that each FaultTicket generation is a blocking call to the Azure endpoint.

*Escalation rate* was measured by running the Isolation Forest on the full 13-bus validation set (n=2,353) and recording the fraction of events flagged for Layer 2 escalation. The noise sensitivity protocol is described in Section 4.5. The RAG retrieval and faithfulness evaluation methodology is described in Section 5.8.

**4.4 Manual Baseline Definition**

The manual diagnostic workflow baseline represents the process from fault alarm receipt to a completed, SOP-backed diagnostic action plan available in operator hands, covering alarm interpretation, SCADA telemetry review, fault section identification, SOP lookup, and action plan documentation. In conventional manual distribution fault management, operators receive alarms in the control room and must interpret sensor data, identify the faulted network section, and consult documentation before formulating a response. This process is characterized in the FDIR literature as taking tens of minutes under manual operation \[20\]\[23\]. Izadi, Farajollahi, and Safdarian document 20 minutes as the representative time for crews to determine the faulted section through manual investigation in standard distribution network fault management workflows \[21\]. This 20-minute figure applies specifically to fault section identification, the diagnostic step MAFD automates, and does not include the physical repair and network restoration that follow. Total outage restoration time, which includes those downstream activities, was 2.03 hours on average for the regional utility partner in 2018 \[19\].

**4.5 Synthetic Normal Data Justification and Noise Sensitivity Protocol**

The Isolation Forest anomaly trigger requires normal operating data for unsupervised training, which the IEEE testbed fault exports do not contain by construction. Normal event rows were generated using a Cholesky-factored multivariate normal distribution estimated from the calm tails of the fault feature distributions, as described in Section 4.2. A reasonable question is whether this Gaussian approximation produces artificially favorable anomaly detection results, given that real distribution network background noise is non-Gaussian and includes non-linear load switching events, solar photovoltaic (PV) output fluctuations, and motor inrush transients.

To address this, a noise sensitivity protocol was applied to the 13-bus validation set. The Isolation Forest was trained once on the clean synthetic normal dataset. The validation feature matrix was then corrupted at increasing levels of Gaussian noise, with noise amplitude expressed as a fraction of the per-feature standard deviation of the normal training data. This is the appropriate noise baseline because it reflects variation within the normal operating envelope rather than across the full dataset including fault events, which would overstate noise amplitude by including the large magnitude shifts produced by fault conditions. A separate missing-packet simulation was applied by randomly zeroing a fraction of validation feature values, representing SCADA communication dropouts. All noise injection used random seed 42 for reproducibility.

**5. Results**

**5.1 Layer 1 Detection Performance**

Table 1 presents Isolation Forest performance on the 13-bus held-out validation set alongside the two unsupervised baselines.

**Table 1. Anomaly detection performance, 13-bus validation set (n=2,353: 353 faults, 2,000 normal)**

| **Method** | **Precision** | **Recall** | **F1** | **AUPRC** | **False Alarm Rate** |
|:--:|:--:|:--:|:--:|:--:|:--:|
| Isolation Forest | 0.9513 | 0.9405 | 0.9459 | 0.9868 | 0.0085 |
| One-Class SVM | 0.6107 | 1.0000 | 0.7583 | 1.0000 | 0.1125 |
| Local Outlier Factor | 0.9520 | 0.6742 | 0.7894 | 0.7953 | 0.0060 |

The Isolation Forest confusion matrix on the 13-bus validation set contains 332 true positives, 17 false positives, 21 false negatives, and 1,983 true negatives.

Isolation Forest achieves the strongest F1 score and the most operationally useful balance between recall and FAR. One-Class SVM achieves perfect recall by flagging nearly everything: its FAR of 0.1125 means 225 of the 2,000 normal events would be incorrectly escalated to the LLM coordinator, which is operationally unacceptable at scale. Local Outlier Factor matches Isolation Forest on precision and produces a lower FAR, but its recall collapses to 0.6742, missing 115 of 353 real fault events. Isolation Forest catches 332 of 353 faults while sending only 17 normal events for unnecessary LLM escalation.

Cross-feeder validation on the 34-bus held-out validation set (n=2,353: 353 faults, 2,000 normal) produced precision of 0.9671, recall of 1.000, and a FAR of 0.006. The 34-bus result demonstrates that the Isolation Forest detection approach generalizes across feeder topologies when retrained on feeder-specific normal data, with detection performance equal to or exceeding the 13-bus result. This result is consistent with the underlying physics: the symmetrical component feature representation captures universal electrical fault signatures, specifically deep voltage sag, elevated current, and elevated sequence ratios, that occur regardless of feeder topology, even though the specific normal operating envelope differs by feeder and must be learned from data.

**5.2 Fault Type Classification Performance**

Table 2 presents five-fold cross-validation results for fault type classification on the 13-bus labeled dataset, comparing Random Forest and XGBoost across all eight fault type classes.

**Table 2. Fault type classification, Random Forest vs XGBoost, 5-fold stratified cross-validation (n=1,836, 13-bus). RF: Random Forest; XGB: XGBoost. Bold indicates stronger F1 per class.**

| **Fault Type** | **RF Precision** | **RF Recall** | **RF F1** | **XGB Precision** | **XGB Recall** | **XGB F1** | **Support** |
|:--:|:--:|:--:|:--:|:--:|:--:|:--:|:--:|
| LL | 0.9862 | 0.9931 | 0.9896 | 1.0000 | 1.0000 | **1.0000** | 432 |
| SLG | 0.9464 | 0.9815 | 0.9636 | 0.9453 | 1.0000 | **0.9719** | 432 |
| LLG | 0.9462 | 0.9769 | 0.9613 | 0.9658 | 0.9792 | **0.9724** | 432 |
| OPEN_3PH | 0.6667 | 0.8333 | 0.7407 | 0.9697 | 0.8889 | **0.9275** | 36 |
| LLL | 0.6831 | 0.6736 | **0.6783** | 0.6510 | 0.6736 | 0.6621 | 144 |
| LLLG | 0.6985 | 0.6597 | **0.6786** | 0.6742 | 0.6181 | 0.6449 | 144 |
| OPEN_1PH | 0.6449 | 0.6389 | **0.6419** | 0.5514 | 0.5463 | 0.5488 | 108 |
| OPEN_2PH | 0.6883 | 0.4907 | **0.5730** | 0.6250 | 0.5093 | 0.5612 | 108 |
| **Weighted avg** |  |  | **0.8782** |  |  | **0.8788** | 1,836 |

Overall accuracy: RF 88.18%, XGBoost 88.18%.

XGBoost produces a marginally higher weighted F1 (0.8788 vs 0.8782) and identical overall accuracy (88.18%), confirming that the two classifiers are competitive at the aggregate level. The class-level breakdown reveals a meaningful divergence in where each model is strongest. XGBoost achieves higher F1 on the high-energy, high-volume short-circuit classes: LL (1.000 vs 0.9896), LLG (0.9724 vs 0.9613), SLG (0.9719 vs 0.9636), and OPEN_3PH (0.9275 vs 0.7407). Random Forest is stronger on the lower-energy, ambiguous classes: LLL (0.6783 vs 0.6621), LLLG (0.6786 vs 0.6449), OPEN_1PH (0.6419 vs 0.5488), and OPEN_2PH (0.5730 vs 0.5612). This split is physically interpretable. XGBoost's boosting mechanism assigns higher weight to misclassified samples, which benefits the well-separated high-energy classes where a few hard examples drive gradient updates efficiently. Random Forest's averaging across uncorrelated trees is more conservative and more robust on the low-energy open-conductor classes where feature signals are weak and misclassifications are frequent across both models. The results indicate that Random Forest is the better fit for this deployment context, where operational priority is robustness on the harder, lower-energy fault classes. An open-conductor fault that produces a low-confidence prediction is passed to the LLM reasoning layer with the full per-bus feature vector, the classifier label, and retrieved SOP documentation, although Section 5.8 shows that the reasoning layer also has difficulty separating the open-conductor classes. An ensemble of Random Forest and XGBoost with confidence-weighted voting may outperform either model individually on the full taxonomy and is identified as a direct next step.

**5.3 Fault Category and Location Performance**

Table 3 presents fault category classification results for both classifiers.

**Table 3. Fault category classification, Random Forest vs XGBoost, 5-fold stratified cross-validation (n=1,836, 13-bus). RF: Random Forest; XGB: XGBoost.**

|   **Category**   | **RF F1**  | **XGB F1** | **Support** |
|:----------------:|:----------:|:----------:|:-----------:|
|     SHORT_ZF     |   0.9544   |   0.9525   |    1,188    |
|       OPEN       |   0.9102   |   0.9153   |     252     |
|   SHORT_BOLTED   |   0.8726   |   0.8479   |     396     |
| **Weighted avg** | **0.9307** | **0.9248** |    1,836    |

Overall accuracy: RF 93.08%, XGBoost 92.48%. Category classification substantially outperforms fault type classification in both models because the three-class problem has cleaner inter-class feature separation than the eight-class type problem. Random Forest outperforms XGBoost on fault category classification overall, with the advantage concentrated on the SHORT_BOLTED class (F1 0.8726 vs 0.8479). XGBoost marginally edges Random Forest on the OPEN category (F1 0.9153 vs 0.9102).

Fault location regression on the 13-bus feeder achieved an MAE of 0.0623 km (±0.0141 across folds) and RMSE of 0.0811 km (±0.0279) against ground-truth fault locations spanning 0.02 to 0.40 km. Relative to the testbed feeder span of 0.38 km, the Random Forest MAE corresponds to a relative error of 16.4%. This reflects the limited spatial resolution of the compact testbed rather than an inherent ceiling on regression accuracy: on longer feeders with wider fault location distributions the same physical feature set would be expected to resolve location with greater absolute and relative precision. Location regression results should therefore be interpreted as a lower bound on achievable performance, and evaluation on longer feeder testbeds is a direct next step.

**5.4 Pipeline Latency**

**Table 4. MAFD pipeline latency (ML layer: n=200 fault events; LLM path: n=50 diagnosed events; 13-bus, local hardware)**

Table 4 presents measured latency for the ML detection and classification pipeline and the full end-to-end LLM reasoning path.

| **Component** | **Mean** | **p95** |
|:--:|:--:|:--:|
| ML detection layer (Isolation Forest + Random Forest) | 43.9 ms | 64.6 ms |
| Local heuristic ticket generation | 34.6 ms | 51.6 ms |
| End-to-end, local heuristic path | 78.4 ms | 105.4 ms |
| End-to-end, LLM path (measured, n=50) | 5,505.0 ms | 6,986.1 ms |

Additional ML pipeline percentiles: p99 = 75.3 ms, throughput = 23 events/sec. LLM path throughput is 0.18 events/sec when operating sequentially under rate limiting; coordinator diagnosis only (excluding the ML detection layer) accounts for 5,461.2 ms mean and 6,921.5 ms p95 of the end-to-end LLM path total.

The ML detection layer operates at 43.9 ms mean and 64.6 ms p95 across 200 fault events, with a p99 of 75.3 ms and a throughput of 23 events per second. The local heuristic ticket generation component, which includes the ChromaDB kb_retrieve call for SOP citation, adds 34.6 ms mean and 51.6 ms p95, giving an end-to-end local heuristic path of 78.4 ms mean and 105.4 ms p95.

The LLM path was measured directly on a sample of 50 diagnosed events escalated to the Azure OpenAI gpt-5.4-mini endpoint, with one warm-up call discarded. The end-to-end LLM path, including ML detection, coordination assembly, and LLM generation, measured 5,505.0 ms mean and 6,986.1 ms p95. The coordinator diagnosis component alone, excluding the ML detection layer, accounted for 5,461.2 ms mean and 6,921.5 ms p95, indicating that LLM generation dominates end-to-end latency. LLM path throughput is 0.18 events per second when operating sequentially under rate limiting. This throughput is appropriate for the system's operational design: the 14.8% escalation rate and confidence-based gating concentrate LLM calls on a small fraction of total events, so sequential processing does not create a bottleneck under realistic fault incidence rates.

**5.5 Escalation Rate**

Of the 2,353 events in the 13-bus validation set, 349 (14.8%) were flagged by the Isolation Forest for escalation to the Layer 2 coordinator. The remaining 2,004 events (85.2%) were either logged as normal or held below the escalation threshold without invoking the LLM. The 14.8% escalation rate closely mirrors the 15% fault injection ratio of the validation set, confirming that the Isolation Forest is capturing nearly all genuine fault events and that the coordination gating is not generating substantial false escalations from the normal operating majority. This directly validates the economic viability of the architecture at operational scale: LLM inference is invoked proportionally to true fault incidence rather than to signal volume.

**5.6 Time-to-Diagnostic-Plan**

In conventional manual distribution fault management, utility operators receive alarms, interpret SCADA telemetry, identify the faulted network section, and look up the relevant SOP before formulating a diagnostic action plan. This process takes tens of minutes under manual operation \[20\]\[23\], with 20 minutes documented as a representative time specifically for fault section identification in distribution network fault management workflows \[21\].

The MAFD ML detection and classification layer reduces the sensor-event-to-detection latency to 43.9 ms mean and 64.6 ms at the 95th percentile. In local heuristic mode, adding the kb_retrieve SOP lookup brings the complete end-to-end time-to-diagnostic-plan to 78.4 ms mean and 105.4 ms p95. In LLM-augmented mode, the measured end-to-end time-to-diagnostic-plan is 5,505.0 ms mean and 6,986.1 ms p95. These figures represent a reduction from approximately 20 minutes under manual workflow to approximately 5.5 seconds mean with LLM reasoning, and under 110 milliseconds in local heuristic mode. These figures apply to the specific scope MAFD addresses: fault event detection to completed operator-facing diagnostic action plan. Physical repair and network restoration remain downstream human-in-the-loop activities.

**5.7 Noise Sensitivity**

Table 5 presents Isolation Forest performance under Gaussian measurement noise and missing SCADA packet conditions, following the protocol described in Section 4.5.

**Table 5. Isolation Forest noise sensitivity, 13-bus validation set. Gaussian noise amplitude expressed as fraction of per-feature normal operating standard deviation. Missing packet simulation zeros a random fraction of feature values.**

|    **Condition**    | **Precision** | **Recall** | **F1** | **AUPRC** | **FAR** |
|:-------------------:|:-------------:|:----------:|:------:|:---------:|:-------:|
|  Baseline (clean)   |    0.9513     |   0.9405   | 0.9459 |  0.9868   | 0.0085  |
|  5% Gaussian noise  |    0.9539     |   0.9377   | 0.9457 |  0.9872   | 0.0080  |
| 10% Gaussian noise  |    0.9597     |   0.9433   | 0.9514 |  0.9877   | 0.0070  |
| 20% Gaussian noise  |    0.9432     |   0.9405   | 0.9418 |  0.9857   | 0.0100  |
| 30% Gaussian noise  |    0.9492     |   0.9518   | 0.9505 |  0.9879   | 0.0090  |
| 50% Gaussian noise  |    0.9106     |   0.9518   | 0.9307 |  0.9861   | 0.0165  |
| 5% missing packets  |    0.8981     |   0.9490   | 0.9229 |  0.9798   | 0.0190  |
| 10% missing packets |    0.8052     |   0.9603   | 0.8760 |  0.9799   | 0.0410  |
| 20% missing packets |    0.5518     |   0.9802   | 0.7061 |  0.9634   | 0.1405  |

The Isolation Forest is robust to Gaussian noise up to 50% of normal operating standard deviation, with F1 declining only from 0.9459 to 0.9307. This result directly addresses the question of whether the Cholesky-factored Gaussian normal data approximation produces artificially favorable results. The robustness arises from the physics of fault detection in symmetrical component space: the features that drive anomaly scoring represent deviations from normal operation by one to two orders of magnitude in the case of bolted short circuits. Gaussian measurement noise at 50% of normal operating standard deviation perturbs individual feature values by a fraction of the signal magnitude that separates fault events from normal operation, and is insufficient to collapse the anomaly score below the detection threshold for the large majority of fault events.

Missing packet simulation reveals a more meaningful degradation boundary. At 5% and 10% packet loss, F1 degrades gracefully to 0.9229 and 0.8760 respectively as precision falls while recall remains strong. Packet loss zeroes affected features entirely, reducing available information without introducing misleading values. At 20% packet loss, F1 falls to 0.7061 as the FAR rises substantially (0.1405), reflecting the point at which wholesale feature dropout disrupts the anomaly score distribution for both normal and fault events. Sustained 20% SCADA packet loss is an extreme condition substantially beyond typical utility communication reliability targets. These results indicate the architecture degrades more gracefully under packet loss than under high-amplitude noise, which is consistent with the operational characteristics of real SCADA communication channels where dropout is preferable to corruption.

**5.8 RAG Retrieval and Faithfulness Evaluation**

Quantitative evaluation of the Layer 2 RAG component used 24 diagnostic scenarios, labeled T01 to T24: 20 fault scenarios covering the eight fault type classes and four operational overload scenarios. Each scenario comprised a retrieval query and a detection payload. The query described the fault class in words. The payload carried the feeder, severity, anomaly score, and the min_Va, max_Ia, I0/I1, and I2/I1 values of the most disturbed bus. The payload omitted the classifier's fault type label, so the agent inferred the fault type from the signature values alone. The signature values were set by the authors as representative values for each class rather than drawn from testbed event rows. The evaluation differs from deployment in two further ways: in deployment, the coordinator writes its own kb_retrieve query naming the fault type it infers and also receives the classifier label, whereas the evaluation used a fixed query per scenario and withheld the label.

Ground truth SOP relevance was established per fault class as the fault-type SOP together with its designated companion procedure. SLG and open-conductor scenarios map to the corresponding fault-type SOP and SOP-HIZ-010. LL and LLG scenarios map to SOP-LL-006 and SOP-LLG-007. LLL and LLLG scenarios map to SOP-3PH-008. Overload scenarios map to SOP-OVLD-001 and SOP-THFT-003. Context precision is bounded at 0.50 for fault classes with a single relevant document at k=2.

*Retrieval evaluation:* Context precision (CP) and context recall (CR) were computed against this ground truth with top-k retrieval at k=2. Retrieval in this evaluation used term frequency-inverse document frequency (TF-IDF) cosine similarity over the 12 SOP documents, as implemented in the evaluation script, rather than the ChromaDB dense embeddings used by the deployed system (Section 3.4.1). Retrieval results were identical across all four runs because TF-IDF retrieval is deterministic. The primary fault-type SOP was among the top two retrieved documents in all 24 scenarios (Hit@2 = 1.000). Because each query names the fault class, Hit@2 measures retrieval given a correct class label, not retrieval from the signature alone. CP and CR fall below 1.0 for three reasons. LLL and LLLG scenarios have a single relevant document, so CP is bounded at 0.50 while CR is 1.0. In SLG and open-conductor scenarios, SOP-HIZ-010 was never retrieved, and a non-relevant SOP, most often SOP-MISC-002, filled the second position. In LL and LLG scenarios, SOP-MISC-002 replaced the companion SOP in four of five scenarios. Overload scenarios retrieved both relevant SOPs.

*Faithfulness evaluation:* For each scenario, a FaultTicket was generated by calling the Azure OpenAI gpt-5.4-mini endpoint using the deployed coordinator system prompt, the detection payload, and the retrieved SOP context. The same endpoint was used as a judge with an explicit grounding protocol: the judge received the same input the generator received, including the detection payload and full SOP text. A claim that restates a detection payload value or applies a signature rule from the retrieved SOP to a payload value is grounded. Judge or generation failures are excluded from the faithfulness mean and labeled in the output. Faithfulness score is computed as grounded claims divided by total claims per scenario. The evaluation was conducted across four independent runs at temperature 0.1 to characterize run-to-run variability. Because the same model generated and judged the tickets, the judge may share the generator's errors; Section 6.4 discusses this limitation.

**Table 6. RAG retrieval and faithfulness evaluation, 24 scenarios (20 fault scenarios across eight fault type classes and four overload scenarios), top-k retrieval at k=2 using TF-IDF over the 12 SOPs. Generation and faithfulness judging used Azure OpenAI gpt-5.4-mini at temperature 0.1 over four independent runs. Faithfulness (Mean) is the mean over the scenarios in each class and the four runs. Faithfulness (SD) is the mean, over the scenarios in each class, of each scenario's standard deviation across the four runs. CP is bounded at 0.50 for classes with a single relevant document at k=2.**

| **Fault Type** | **n** | **Context Precision** | **Context Recall** | **Faithfulness (Mean)** | **Faithfulness (SD)** |
|:--:|:--:|:--:|:--:|:--:|:--:|
| LL | 3 | 0.6667 | 0.6667 | 0.9433 | 0.0879 |
| LLG | 2 | 0.5000 | 0.5000 | 0.9155 | 0.1290 |
| LLL | 2 | 0.5000 | 1.0000 | 0.9722 | 0.0555 |
| LLLG | 3 | 0.5000 | 1.0000 | 0.9345 | 0.0763 |
| OPEN_1PH | 3 | 0.5000 | 0.5000 | 0.9896 | 0.0208 |
| OPEN_2PH | 2 | 0.5000 | 0.5000 | 0.9549 | 0.0654 |
| OPEN_3PH | 2 | 0.5000 | 0.5000 | 0.9549 | 0.0654 |
| OVERLOAD | 4 | 1.0000 | 1.0000 | 0.9302 | 0.1267 |
| SLG | 3 | 0.5000 | 0.5000 | 0.9327 | 0.1180 |
| **Mean** | **24** | **0.6042** | **0.7083** | **0.9465** | **0.0853** |

The mean hallucination rate, defined as one minus faithfulness, was 0.0535. Mean faithfulness per run ranged from 0.9126 to 0.9697, with a standard deviation of 0.0270 between the four run means.

CP of 0.6042 and CR of 0.7083 were identical across all four runs. The values below 1.0 follow from the single-document ground truth for three-phase classes and the retrieval substitutions described above, while the primary fault-type SOP was retrieved in every scenario.

Mean faithfulness was 0.9465. Six scenarios achieved perfect faithfulness on every run: T04 and T06 (LL), T09 (LLL), T14 and T15 (OPEN_1PH), and T21 (OVERLOAD). The two scenarios with the highest run-to-run variability were T05 (LL, standard deviation 0.26, minimum 0.44 across runs) and T01 (SLG, standard deviation 0.21, minimum 0.57). The judge counted restated payload values and SOP signature rules applied to payload values as grounded, so an ungrounded claim is one the judge could not trace to either source. The evaluation did not separately check whether ungrounded claims were factually wrong.

Faithfulness measures whether each claim is supported by the payload and retrieved SOPs, not whether the diagnosis is correct. To measure correctness, the fault type named in each generated ticket was compared with the scenario's true class. Across the 96 tickets from four runs, the agent named the exact fault class in 76 (79.2%; 75.0%, 75.0%, 87.5%, and 79.2% per run) and the correct fault category (short circuit, open conductor, or overload) in 92 (95.8%). Short-circuit scenarios were classified correctly in 50 of 52 tickets and overload scenarios in 16 of 16. Open-conductor scenarios were classified correctly in 10 of 28 tickets. The agent most often under-counted the open phases, labeled an open-conductor scenario as LLG in four tickets, and named an open-conductor fault without the number of open phases in three OPEN_1PH tickets, which were counted as incorrect. Of the 20 tickets with an incorrect fault class, 13 received a faithfulness score of 1.0, so faithfulness and diagnostic accuracy must be reported separately.

**6. Discussion**

**6.1 What the Results Demonstrate**

The Isolation Forest achieves a FAR of 0.0085 on the 13-bus validation set, meaning fewer than 1 in 100 normal operating events is incorrectly escalated. At the same time it catches 94.1% of real fault events. That combination is what makes the architecture economically viable: the LLM coordinator is invoked for 14.8% of total events, concentrated almost entirely on true faults, not on noise.

The cross-feeder result matters. Perfect recall on the 34-bus feeder (1.000) with only a change in training data and no change in architecture confirms that the detection component generalizes as expected. The feature schema is physics-based and feeder-agnostic; the normal operating envelope is feeder-specific and learned from data. Redeployment to a new feeder requires generating new normal training data and retraining the Isolation Forest. It does not require any architectural change.

The class-level performance split documented in Section 5.2 motivates the role of the LLM reasoning layer. The layer is intended to handle the ambiguous fault signatures that challenge tree-based classifiers, such as balanced three-phase and open-conductor events where sequence component ratios are weak or overlapping, by reasoning over the full per-bus feature vector alongside the classifier label and retrieved SOP context. The Layer 2 evaluation does not yet support this role for open-conductor faults: without the classifier label, the agent named the correct open-conductor class in 10 of 28 tickets (Section 5.8). Whether the classifier label and testbed-derived payloads improve open-conductor diagnosis remains to be tested.

**6.2 On Feeder Generalizability**

The feeder-specific classifier is a real limitation that deserves a direct response. The feature schema, six symmetrical component features per bus, is defined by physics and applies to any feeder from which three-phase waveform data can be extracted. The Isolation Forest model transfers with only normal data retraining, as the 34-bus result confirms. The Random Forest classifier requires labeled fault data for the target feeder because the specific column-per-bus schema encodes topology. However, generating labeled fault data for a new feeder from simulation is standard practice in distribution protection engineering. The path to feeder-agnostic classification is to represent each fault event as topology-independent aggregate features, for example the maximum I0/I1 across all buses rather than per-bus I0/I1 values. That reformulation does not require changing the architecture, the pipeline, or the SOP retrieval layer. It requires reformulating the feature matrix and retraining.

**6.3 On the Self-Hosted Embedding Approach**

Using BAAI/bge-small-en-v1.5 \[22\] rather than a commercial embedding API is not a performance compromise for this application. For the SOP retrieval task, which involves matching fault signature descriptions against a 12-document SOP corpus, the 384-dimensional local model is entirely adequate. It produces semantically meaningful embeddings for the domain vocabulary of grid protection procedures and operates in well under 1 second for the retrieval queries generated by the coordinator. The more important point is the principle it instantiates: grid operational data, including the SOP corpus, never leaves the utility's infrastructure. That is the requirement, and this architecture satisfies it. The same principle extends to the operator dashboard: the Jamaica basemap, parish boundaries, and feeder topology overlay are served from self-hosted PMTiles and GeoJSON assets with no external network dependency, ensuring the complete operator-facing layer remains within the utility's infrastructure perimeter.

**6.4 Limitations**

*Data limitations:* The evaluation relies on IEEE standard testbed simulation data. Generalization to live operational sensor streams from physical grid infrastructure has not yet been validated. Real sensor data introduces calibration drift, communication interruptions, multi-path noise, and fault signatures not fully captured in standard simulation benchmarks. The 34-bus dataset's severe OPEN class imbalance prevented classification evaluation on that feeder, limiting confidence in OPEN class classification performance beyond the 13-bus testbed. Two important operating conditions are not addressed in the current evaluation. High-impedance faults (HIFs), such as a conductor contacting a tree branch or dry soil, produce low-amplitude arcing currents that do not generate the pronounced voltage sag and current surge signatures the current feature set relies on for anomaly detection. Layer 1 is scoped to low-impedance structural faults where symmetrical component feature contrast is sufficient for reliable anomaly scoring. Dedicated HIF detection models incorporating transient energy analysis or waveform morphology features are identified as a future Layer 1 enhancement; the SOP corpus already includes a High-Impedance Fault response document to support Layer 2 diagnostic guidance once Layer 1 detection is extended to cover this fault class.

Grid-following Inverter-Based Resources (IBR), including solar PV and battery storage inverters, regulate fault current through power electronics current-limiting controls, restricting their short-circuit contribution to approximately 1.1 to 1.5 per unit of rated current \[26\]\[27\]. Conventional synchronous generators produce fault currents of 3 to 10 per unit or more. This difference has two direct consequences for the MAFD feature vector. First, the max_I<sub>a</sub> feature, which captures peak phase current magnitude and is among the strongest discriminators between normal operation and fault conditions in the current training data, will show no pronounced surge in IBR-dominated feeders during fault events. Second, the I<sub>0</sub>/I<sub>1</sub> and I<sub>2</sub>/I<sub>1</sub> sequence ratio features rely on the availability of negative-sequence and zero-sequence current components, which IBR current-limiting controls can actively suppress to near zero even during asymmetric fault conditions \[27\]. The implication is that MAFD's Layer 1 detection sensitivity degrades under high IBR penetration for the same physical reason that conventional overcurrent relays lose sensitivity: the current surge that separates fault events from normal operation becomes smaller and less distinctive as IBR displaces synchronous generation. Adapting the feature representation for IBR-dominated feeders requires either incorporating voltage-rate-of-change features, which remain responsive to fault conditions even when current magnitude is limited, or retraining the detection models on fault data generated from IBR-inclusive network simulations. Both IBR penetration and High-Impedance Faults are priority stress-test scenarios for the live feeder evaluation phase of this work.

*Engineering gaps:* The feature extraction signal processing (DFT phasor estimation, symmetrical components, and per-bus reduction) is implemented and unit-tested, but the Kafka worker that would consume raw.signals and publish feeder.events is not yet built. The evaluated system replays pre-reduced event rows from testbed exports onto feeder.events. The live integration, requiring raw.signals to carry full three-phase waveform samples rather than single-magnitude SCADA readings, is the outstanding engineering task before real-time operation against live sensor streams.

*Evaluation gaps:* LLM path latency was measured directly on a sample of 50 diagnosed events escalated to the Azure OpenAI gpt-5.4-mini endpoint under sequential, rate-limited conditions, yielding 5,505.0 ms mean and 6,986.1 ms p95 end-to-end. These values reflect the operational constraint that each FaultTicket generation is a blocking call; latency under concurrent production load may differ and warrants measurement against the deployed infrastructure.

The Layer 2 evaluation has five further limitations. First, the same model, gpt-5.4-mini, generated and judged the tickets, so the judge may share the generator's errors, and a cross-judge check with a model from a different family has not been run. Second, the scenario payloads were set by the authors rather than drawn from testbed event rows. Third, each retrieval query names the fault class, so the retrieval results describe retrieval given a correct class label. Fourth, retrieval used TF-IDF rather than the deployed dense retriever, so CP, CR, and Hit@2 describe the TF-IDF retriever. Fifth, the agent named the exact fault class in 79.2% of tickets and in 10 of 28 open-conductor tickets, so faithfulness alone overstates diagnostic quality. CP of 0.6042 and CR of 0.7083 are bounded by the ground truth structure described in Section 5.8, and any follow-on RAGAS \[28\] evaluation would extend these measures.

The current Layer 1 baselines include One-Class SVM and Local Outlier Factor as unsupervised comparators for the Isolation Forest anomaly trigger, and XGBoost \[24\] as a supervised classifier comparator for the Random Forest. A class of topology-aware models, specifically Graph Neural Networks (GNNs), including Graph Convolutional Network (GCN) and Graph Attention Network (GAT) architectures, was not evaluated. GNN-based approaches represent the distribution network as a graph G=(V,E) where buses are nodes and feeder lines are edges, allowing models to encode feeder topology directly rather than relying on bus-aggregated feature representations. The topology-awareness of GNNs becomes operationally significant specifically when feeder topology changes through tie-switch operations or sectionalizing switch reconfiguration. When a tie-switch closes to restore supply to an unfaulted section, the network adjacency matrix changes: bus pairs that were previously disconnected become connected, and power flows redistribute across a different path. A static per-bus feature matrix, such as the one used in MAFD's Layer 1, does not encode this adjacency change. Karabulut, Manna, and Develder evaluated this degradation quantitatively on the IEEE 123-node distribution testbed: pure sequential models experienced F1-score reductions of up to 60% under topology change, while GNN-based models with graph attention mechanisms maintained performance with only approximately 12% F1 degradation \[25\]. This quantitative gap motivates a GNN comparison as the next ML development priority for MAFD once the dataset is reformatted with feeder-specific adjacency matrices.

**6.5 Future Work**

The SOP corpus comprises 12 documents: four operational SOPs, six fault-type SOPs including high-impedance fault response, and two restoration SOPs. The Layer 2 priorities are to improve open-conductor fault-type accuracy, to reduce run-to-run variability for T05 (LL) and T01 (SLG), to replace the hand-set scenario payloads with testbed-derived rows, to repeat the retrieval evaluation with the deployed ChromaDB retriever, and to add a cross-judge faithfulness check before any follow-on RAGAS \[28\] evaluation.

Feature engineering adaptation for IBR-penetrated feeders, incorporating voltage-rate-of-change and pre-fault voltage magnitude features that remain discriminative when current-limiting controls suppress conventional fault current signatures, is the primary feature engineering priority before evaluation against live Caribbean distribution data.

The highest-priority engineering task is completing the raw.signals to feeder.events feature-extraction worker to enable live detection against real sensor streams. The highest-priority ML task is reformulating the Random Forest classifier on topology-independent aggregate features to support cross-feeder deployment, followed by evaluation of a Random Forest and XGBoost ensemble with confidence-weighted voting. A comparative evaluation against a GCN baseline on a graph-structured reformulation of the testbed data would directly address the topology-awareness limitation. Evaluation against real fault records and SCADA data from the utility partner is the critical validation step before any production deployment. Integration of a power flow verification gate, such as OpenDSS, into the LangGraph state loop as a post-generation validation step before ticket presentation to the operator is a concrete future architecture extension that would add computational constraint-checking to the current text-grounded reasoning. Cybersecurity controls governing Kafka topic access, SOP corpus integrity, and agent communication channels are prerequisites for OT environment deployment. Integration with the utility's existing SCADA and Outage Management System (OMS) interfaces would validate the deployment stack under production-representative conditions.

**7. Conclusion**

This paper presented MAFD, a two-layer multi-agent system for electrical grid fault detection and diagnosis, developed in the AI and Power Laboratories at the University of Technology, Jamaica, in partnership with a regional Caribbean power distribution utility. The first detection layer combines an Isolation Forest unsupervised anomaly trigger with a supervised Random Forest classifier that activates on confirmed fault events to predict fault type, category, and location across eight fault type classes. On the IEEE 13-bus held-out validation set (n=2,353), the Isolation Forest achieved precision of 0.9513, recall of 0.9405, F1 of 0.9459, AUPRC of 0.9868, and a FAR of 0.0085, outperforming One-Class SVM (F1 0.7583) and Local Outlier Factor (F1 0.7894, recall 0.6742). Cross-feeder validation on the 34-bus feeder produced perfect recall of 1.000. Noise sensitivity analysis confirms F1 of 0.9307 at 50% additive Gaussian noise and graceful degradation to F1 of 0.8760 at 10% SCADA packet loss. Random Forest and XGBoost both achieved 88.18% overall accuracy across eight fault types, with Random Forest demonstrating greater robustness on ambiguous low-energy fault classes and 93.08% accuracy on three fault categories. Fault location regression achieved MAE of 0.0623 km, representing a relative error of 16.4% over the 0.38 km testbed feeder span. The second layer applies a LangGraph ReAct reasoning agent over a ChromaDB vector store embedded with self-hosted BAAI/bge-small-en-v1.5 dense vectors, grounded in the retrieval-augmented generation framework, to produce root cause analysis, severity classification, and operator-facing diagnostic summaries with traceable SOP citations. A structured 24-scenario Layer 2 evaluation using TF-IDF retrieval over the SOP corpus and an LLM judge, conducted across four independent runs, retrieved the primary fault-type SOP in every scenario and yielded a mean faithfulness score of 0.9465 and a mean hallucination rate of 0.0535, while the generated tickets named the correct fault class in 79.2% of cases, with most errors among open-conductor faults. The ML detection and classification pipeline operates at 43.9 ms mean and 64.6 ms p95 latency; end-to-end time-to-diagnostic-plan is approximately 5.5 seconds mean via measured LLM reasoning and under 110 milliseconds in local heuristic mode, compared to approximately 20 minutes under manual workflow. The system operates without cloud API dependency via self-hosted embeddings and a local heuristic fallback, satisfying data sovereignty requirements for utility OT deployment. MAFD establishes a practical, reproducible design pattern for AI deployment in safety-critical utility environments where detection accuracy, fault interpretability, output traceability, and data sovereignty are simultaneous operational requirements. All empirical results reported in this paper are reproducible from the documented methodology in Section 4, with reproduction scripts available upon request from the corresponding authors.

**Funding**

This research received no external funding.

**Conflicts of Interest**

The authors declare no conflict of interest.

**Availability of Code and Data**

The evaluation methodology is described in full detail in Section 4, including fixed random seeds, training set construction procedures, model parameters, and cross-validation configuration, sufficient to permit independent replication of all reported results. The IEEE 13-bus and IEEE 34-bus distribution network testbed datasets used for evaluation are standard public benchmarks available through the IEEE Power and Energy Society (PES) test feeder repository. Reproduction scripts for all tables and results are available upon request from the corresponding authors.

**References**

\[1\] J. Lee, J. Singh, and M. Azamfar, "Industrial AI: Is it manufacturing's guiding light?," *Manufacturing Leadership Journal*, 2019, pp. 26–36, doi: 10.7945/tt9s-gz25.

\[2\] F. T. Liu, K. M. Ting, and Z.-H. Zhou, "Isolation Forest," in *Proc. 8th IEEE Int. Conf. Data Mining (ICDM)*, Pisa, Italy, Dec. 2008, pp. 413–422, doi: 10.1109/ICDM.2008.17.

\[3\] F. T. Liu, K. M. Ting, and Z.-H. Zhou, "Isolation-based anomaly detection," *ACM Trans. Knowl. Discov. Data*, vol. 6, no. 1, Art. 3, Mar. 2012, doi: 10.1145/2133360.2133363.

\[4\] S. Yao, J. Zhao, D. Yu, N. Du, I. Shafran, K. Narasimhan, and Y. Cao, "ReAct: Synergizing reasoning and acting in language models," in *Proc. 11th Int. Conf. Learning Representations (ICLR)*, 2023, arXiv:2210.03629.

\[5\] X. Wu, H. Zhao, W. Xu, W. Pan, Q. Ji, and X. Hua, "Fault diagnosis of the distribution network based on the D-S evidence theory Bayesian network," *Frontiers in Energy Research*, vol. 12, Art. 1422639, 2024, doi: 10.3389/fenrg.2024.1422639.

\[6\] F. Castelletti, F. Niro, M. Denti, D. Tessera, and A. Pozzi, "Bayesian learning of causal networks for unsupervised fault diagnosis in distributed energy systems," *IEEE Access*, vol. 12, pp. 61185–61197, 2024, doi: 10.1109/ACCESS.2024.3394046.

\[7\] M. M. Mansour, M. A. A. Wahab, and W. M. Soliman, "Bayesian networks for fault diagnosis of a large power station and its transmission lines," *Electric Power Components and Systems*, vol. 40, no. 8, pp. 845–863, 2012, doi: 10.1080/15325008.2012.666615.

\[8\] X. Zhao, X. Wang, and M. W. Golay, "Bayesian network-based fault diagnostic system for nuclear power plant assets," *Nuclear Technology*, vol. 209, no. 3, pp. 401–418, 2023, doi: 10.1080/00295450.2022.2142445.

\[9\] M. Wooldridge, *An Introduction to MultiAgent Systems*, 2nd ed. Chichester, U.K.: John Wiley & Sons, 2009, ISBN 978-0-470-51946-2.

\[10\] S. S. Binyamin and S. Ben Slama, "Multi-agent systems for resource allocation and scheduling in a smart grid," *Sensors*, vol. 22, no. 21, Art. 8099, 2022, doi: 10.3390/s22218099.

\[11\] Y. Izmirlioglu, L. Pham, T. C. Son, and E. Pontelli, "A survey of multi-agent systems for smartgrids," *Energies*, vol. 17, no. 15, Art. 3620, 2024, doi: 10.3390/en17153620.

\[12\] W. Zhu, "Multi-agent based distributed computing for photovoltaic systems economic dispatch using modified exact diffusion strategy," *Internet Technology Letters*, vol. 8, no. 6, Art. e70124, 2025, doi: 10.1002/itl2.70124.

\[13\] G. Banerjee, C. Hachmann, J. Lipphardt, N. Wiese, and M. Braun, "Adaptive hybrid overcurrent protection scheme with high shares of distributed energy resources," *Energies*, vol. 17, no. 24, Art. 6422, 2024, doi: 10.3390/en17246422.

\[14\] P. Lewis, E. Perez, A. Piktus, F. Petroni, V. Karpukhin, N. Goyal, H. Küttler, M. Lewis, W.-T. Yih, T. Rocktäschel, S. Riedel, and D. Kiela, "Retrieval-augmented generation for knowledge-intensive NLP tasks," in *Advances in Neural Information Processing Systems (NeurIPS)*, vol. 33, pp. 9459–9474, 2020.

\[15\] J. J. Q. Yu, Y. Hou, A. Y. S. Lam, and V. O. K. Li, "Intelligent fault detection scheme for microgrids with wavelet-based deep neural networks," *IEEE Trans. Smart Grid*, vol. 10, no. 2, pp. 1694–1703, Mar. 2019, doi: 10.1109/TSG.2017.2776310.

\[16\] A. Hanif, S. Ali, and A. Ahmed, "A framework for fault diagnosis using continuous Bayesian network and causal inference," in *Proc. 2021 IEEE 19th Int. Conf. Industrial Informatics (INDIN)*, Jul. 2021, pp. 1–8, doi: 10.1109/INDIN45523.2021.9557490.

\[17\] Y. Zhang, A. M. Saber, A. Youssef, and D. Kundur, "Grid-Agent: An LLM-powered multi-agent system for power grid control," arXiv:2508.05702, 2025.

\[18\] L. Bahr, C. Wehner, J. Wewerka, J. Bittencourt, U. Schmid, and R. Daub, "Knowledge graph enhanced retrieval-augmented generation for failure mode and effects analysis," *Journal of Industrial Information Integration*, vol. 45, Art. 100807, 2025, doi: 10.1016/j.jii.2025.100807.

\[19\] Jamaica Public Service Company Limited, *Five Year Business Plan 2019–2024*, public version. Kingston, Jamaica: Office of Utilities Regulation, 2021. \[Online\]. Available: <https://our.org.jm/wp-content/uploads/2021/04/jps_5_year_business_plan_-_public_version.pdf>

\[20\] A. Zidan, M. Khairalla, A. M. Abdrabou, T. Khalifa, K. Shaban, A. Abdrabou, R. El Shatshat, and A. M. Gaouda, "Fault detection, isolation, and service restoration in distribution systems: State-of-the-art and future trends," *IEEE Trans. Smart Grid*, vol. 8, no. 5, pp. 2170–2185, Sept. 2017, doi: 10.1109/TSG.2016.2517620.

\[21\] M. Izadi, M. Farajollahi, and A. Safdarian, "Switch deployment in distribution networks," in *Electric Distribution Network Management and Control* (Power Systems series), A. Arefi, F. Shahnia, and G. Ledwich, Eds. Singapore: Springer, 2018, pp. 179–233, doi: 10.1007/978-981-10-7001-3_8.

\[22\] S. Xiao, Z. Liu, P. Zhang, and N. Muennighoff, "C-Pack: Packaged resources to advance general Chinese embedding," arXiv:2309.07597, 2023.

\[23\] M.-Y. Chow, L. S. Taylor, and M.-S. Chow, "Time of outage restoration analysis in distribution systems," *IEEE Trans. Power Delivery*, vol. 11, no. 3, pp. 1652–1658, Jul. 1996, doi: 10.1109/61.517530.

\[24\] T. Chen and C. Guestrin, "XGBoost: A scalable tree boosting system," in *Proc. 22nd ACM SIGKDD Int. Conf. Knowledge Discovery and Data Mining (KDD)*, San Francisco, CA, Aug. 2016, pp. 785–794, doi: 10.1145/2939672.2939785.

\[25\] B. Karabulut, C. Manna, and C. Develder, "Generalization of graph neural network models for distribution grid fault detection," in *Proc. 2025 IEEE Int. Conf. Communications, Control, and Computing Technologies for Smart Grids (SmartGridComm)*, IEEE, 2025, pp. 1–7, doi: 10.1109/SmartGridComm65349.2025.11204594.

\[26\] M. A. Haj-Ahmed and M. G. Hariri, "PyProD: A machine learning-friendly platform for protection analytics in distribution systems," arXiv:2109.05802, 2021.

\[27\] J. Zhao, F. Bouffard, and G. Joós, "Pre-fault voltage discrimination and time-domain protection for distribution networks with inverter-based resources," arXiv:2606.11135, 2026.

\[28\] S. Es, J. James, L.-E. Anke, and M. Dzikovska, "RAGAS: Automated evaluation of retrieval augmented generation," arXiv:2309.15217, 2023.
