# MEDORA | MediFlow AI
### Intelligent Multi-Agent Emergency Healthcare Coordination

**One emergency. Multiple hospitals. One intelligent coordination network.**

MEDORA is an AI-powered emergency healthcare coordination platform that helps emergency response teams identify suitable hospitals, evaluate available resources, optimize patient-to-hospital allocation and reassess decisions when hospital conditions change.

By combining **Machine Learning, Multi-Agent AI, Mathematical Optimization and Real-Time Coordination**, MEDORA aims to make emergency resource allocation faster, more transparent and resource-aware.

> **Core idea:** Don't just find the nearest hospital. Find a suitable hospital that can meet the patient's requirements while considering the resources and constraints of the entire hospital network.

---

## 🎯 The Problem

During emergencies, choosing an appropriate hospital is not simply a distance-based decision.

Emergency coordinators must consider:

- General and ICU bed availability.
- Medical equipment and specialist requirements.
- Hospital operational status and resource limitations.
- Ambulance availability and travel distance.
- Fluctuating emergency demand.
- Competing requests for limited hospital resources.
- Changes in hospital capacity after an allocation recommendation.

Traditional manual coordination and isolated hospital information systems can make it difficult to evaluate all these factors together.

A hospital may be nearby but lack the required resources. Another hospital may have capacity but be temporarily restricted. A previously suitable hospital may become unavailable before a patient arrives.

**The challenge:** How can emergency coordinators make better-informed allocation decisions across a network of hospitals while avoiding resource conflicts and retaining human control?

---

## 💡 Our Solution

MEDORA brings hospital intelligence, dispatch recommendations, resource optimization and dynamic replanning into one coordinated workflow.

The platform:

1. Receives an emergency request and its required resources.
2. Evaluates hospital availability and operational eligibility.
3. Predicts general bed availability, ICU availability and emergency demand.
4. Identifies compatible hospitals and ranks suitable options.
5. Optimizes assignments while respecting resource constraints.
6. Presents recommendations for authorized human review.
7. Reassesses and recalculates recommendations when conditions change.
8. Maintains execution records, approval decisions and audit information.

Instead of relying on one large AI model, MEDORA separates the problem into specialized components that collaborate through a coordinated workflow.

---

## 🏗️ System Architecture

![MEDORA | MediFlow AI System Architecture](docs/images/mediflow-architecture.jpg)
*Figure 1: End-to-end 5-layer architecture — Frontend Command Centre, FastAPI Backend, Multi-Agent AI Intelligence (LangGraph + OR-Tools), XGBoost ML Forecasting, and Supabase PostgreSQL with Human-in-the-Loop approval.*

```mermaid
flowchart TD
    A["Emergency Incident Intake"] --> B["FastAPI Backend"]
    B --> C["Hospital Intelligence Agent"]

    C --> D["ML Prediction Engine"]
    D --> E["Intelligent Dispatch Agent"]

    E --> F["Resource Optimization Engine"]
    F --> G["LangGraph Multi-Agent Orchestrator"]

    G --> H{"Human Review"}

    H -->|Approved| I["Manual Dispatch Coordination"]
    H -->|Rejected / Conditions Changed| J["Dynamic Replanning Engine"]

    J --> C

    B <--> K[("Supabase PostgreSQL")]
    G --> L["Execution & Audit Records"]
    L --> K

    M["React Emergency Command Centre"] <--> B
```

### Architecture Layers

| Layer | Responsibility |
|---|---|
| Presentation | React dashboard for emergency operations and monitoring |
| Backend | FastAPI services, REST APIs and application workflows |
| Data | PostgreSQL/Supabase hospital, patient, emergency and allocation records |
| Intelligence | ML prediction and specialized AI agents |
| Optimization | Constraint-aware multi-patient allocation using OR-Tools |
| Orchestration | LangGraph workflow coordination and checkpointing |
| Security | Authentication, role-based access and hospital-level authorization |
| Monitoring | Execution history, audit records and WebSocket event streaming |

---

## 🖼️ Platform Showcase

![MEDORA Landing Page](docs/images/medora-landing.jpg)
*Figure 2: MEDORA Intelligent Healthcare Network landing experience featuring an interactive 3D emergency hospital scene.*

![MEDORA Agent Activity & Human-in-the-Loop Approval](docs/images/medora-agent-activity.jpg)
*Figure 3: Multi-agent coordination pipeline showing completed assessment stages and paused Human-in-the-Loop approval gates before hospital assignment.*

![MEDORA Resource & Bed Forecasts](docs/images/medora-resource-forecasts.jpg)
*Figure 4: Interactive hospital load scenario simulator comparing 3-hour XGBoost general and ICU bed usage forecasts against open capacity.*

---

## 🤖 Multi-Agent Intelligence

MEDORA uses specialized AI components instead of depending on a single decision-making model.

### 1. Hospital Intelligence Agent

**Question it answers:** Which hospitals are operationally eligible for consideration?

Responsibilities:

- Evaluates hospital operational status.
- Examines resource availability and restrictions.
- Builds hospital intelligence features.
- Identifies eligible, restricted and unavailable hospitals.
- Generates structured hospital intelligence reports.

### 2. Intelligent Dispatch Agent

**Question it answers:** Which hospitals are suitable for this emergency?

Responsibilities:

- Checks hospital and patient requirement compatibility.
- Evaluates distance-related suitability.
- Ranks eligible hospital candidates.
- Produces structured dispatch recommendations.

### 3. Resource Optimization Engine

**Question it answers:** How should multiple emergencies be assigned without violating resource constraints?

Responsibilities:

- Builds allocation batches.
- Evaluates resource constraints.
- Handles competing patient requirements.
- Detects resource conflicts.
- Optimizes assignments using Google OR-Tools CP-SAT.
- Escalates cases when suitable assignments cannot be established.

### 4. Multi-Agent Orchestrator

**Question it answers:** How do the intelligence components work together?

Responsibilities:

- Coordinates agent execution.
- Maintains shared workflow state.
- Controls workflow transitions.
- Supports human approval pauses and resumptions.
- Uses checkpointing to preserve workflow progress.

**Technology:** LangGraph.

### 5. Dynamic Replanning Engine

**Question it answers:** What happens when the original allocation is no longer suitable?

Responsibilities:

- Detects operational changes.
- Reassesses previous recommendations.
- Triggers reoptimization.
- Supports alternative allocation workflows.
- Maintains replanning context and history.

---

## 🧠 Machine Learning Engine

MEDORA includes three trained XGBoost prediction pipelines.

| Model | Prediction Objective |
|---|---|
| General Beds | General bed availability |
| ICU Beds | ICU bed availability |
| Emergency Demand | Future emergency demand |

### Model Evaluation

Recorded training results on synthetic datasets:

| Model | MAE | RMSE | R² |
|---|---:|---:|---:|
| General Beds | 1.2294 | 1.7178 | 0.99948 |
| ICU Beds | 0.1703 | 0.3160 | 0.99889 |
| Emergency Demand | 2.8478 | 3.7035 | 0.79289 |

**Metrics explained:**

- MAE: Average absolute prediction error.
- RMSE: Prediction error with greater penalty for larger errors.
- R²: Proportion of target variance explained by the model.

The models are serialized using Joblib and loaded by the AI engine for inference.

### Training Datasets

Four synthetic datasets were generated:

- `synthetic_bed_occupancy.csv`
- `synthetic_emergency_demand.csv`
- `synthetic_hospital_master.csv`
- `synthetic_hospital_resource_availability.csv`

> **Important:** These metrics are from synthetic data. They do not establish clinical accuracy or guarantee performance on real hospital networks.

---

## 🔄 Dynamic Replanning

A key capability of MEDORA is its ability to reassess recommendations when conditions change.

For example:

1. An emergency receives a hospital recommendation.
2. The recommended hospital becomes unavailable or its resources change.
3. The system detects the changed conditions.
4. Hospital eligibility and dispatch suitability are reassessed.
5. The optimizer evaluates alternatives.
6. A revised recommendation is presented for human review.

This makes MEDORA more than a one-time hospital ranking system: it is designed to support changing emergency conditions throughout the coordination workflow.

---

## 🛡️ Human-in-the-Loop Safety

MEDORA is designed as a decision-support system, not an autonomous medical authority.

The AI system does not independently:

- Diagnose patients.
- Determine clinical severity.
- Confirm hospital capacity from predictions alone.
- Reserve beds.
- Dispatch ambulances.
- Move patients between hospitals.

Recommendations require authorized human review before manual dispatch coordination.

The workflow also supports escalation when:

- No suitable hospital is found.
- Resource constraints cannot be satisfied.
- Optimization reaches its time limit.
- Hospital data is stale or invalid.
- An allocation requires reassessment.

**Human approval is a mandatory part of the allocation workflow.**

---

## 🔐 Authentication and Access Control

MEDORA includes an authentication and authorization layer designed for operational roles.

Implemented security capabilities include:

- Supabase JWT verification.
- Email/password authentication with Argon2id password hashing.
- Google Identity Services token verification.
- HTTP-only session cookies.
- Backend-enforced role-based access control.
- Hospital-level access restrictions for hospital administrators.
- Protected REST API endpoints and WebSocket connections.
- Server-derived reviewer identity.
- Rejection of forged client-supplied roles and reviewer identities.

### Supported Roles

| Role | Access |
|---|---|
| ADMIN | Administrative and system-wide operations |
| HOSPITAL_ADMIN | Authorized operations for the assigned hospital |
| DISPATCH_OPERATOR | Emergency intake and operational coordination |
| VIEWER | Read-only monitoring and reference information |

Live Supabase authentication requires the corresponding environment configuration and approved database migration. See the authentication report for the current setup and outstanding prerequisites.

---

## 🛠️ Technology Stack

| Component | Technology |
|---|---|
| Programming | Python, TypeScript, JavaScript |
| Frontend | React, Vite, Tailwind CSS |
| Backend | FastAPI |
| Database | PostgreSQL, Supabase |
| ORM and Migrations | SQLAlchemy, Alembic |
| Machine Learning | XGBoost, Scikit-learn |
| Data Processing | Pandas, NumPy |
| Optimization | Google OR-Tools CP-SAT |
| Multi-Agent Workflow | LangGraph |
| Model Storage | Joblib |
| Authentication | Supabase Auth, JWT, Argon2id, Google Identity Services |
| Real-Time Communication | WebSockets |
| Testing | Pytest |
| Deployment | Docker |

---

## 📁 Project Structure

```text
MEDORA/
│
├── ai_engine_api/                  # Central AI engine API and services
├── backend/                        # FastAPI application and database layer
├── frontend/                       # React dashboard
│
├── hospital_intelligence_agent/    # Hospital intelligence
├── intelligent_dispatch_agent/    # Dispatch suitability and ranking
├── resource_optimization_engine/   # OR-Tools optimization
├── mediflow_orchestrator/          # LangGraph orchestration
├── dynamic_replanning/             # Reassessment and reoptimization
├── integration_contract/           # AI integration schemas and adapter
│
├── mediflow_output/                # Training data, models and reports
├── mediflow_trained_models/        # Exported model artifacts
├── mediflow_synthetic_data/        # Synthetic datasets
├── hospital_intelligence_output/   # Hospital intelligence reports
├── phase8_validation/              # ML validation and benchmarking
├── phase8_output/                  # Validation reports
│
├── alembic/                        # Database migrations
├── requirements.txt
├── Dockerfile
├── docker-compose.yml
└── README.md
```

---

## 🚀 Getting Started

### Prerequisites

- Python 3.12 or a compatible tested environment.
- Node.js and npm.
- Git.
- PostgreSQL/Supabase credentials for database-backed functionality.
- Docker (recommended for a consistent Linux AI-engine runtime).

### 1. Clone the Repository

```bash
git clone https://github.com/Mokshi-C/MEDORA.git
cd MEDORA
```

### 2. Configure Environment Variables

Copy the example environment files:

```powershell
Copy-Item backend/.env.example backend/.env
Copy-Item frontend/.env.example frontend/.env.local
```

Configure the required database, authentication and frontend values using your own credentials.

Never commit `.env`, private keys, database passwords or service-role keys.

### 3. Install Python Dependencies

```bash
python -m venv .venv
```

Activate the environment:

```powershell
.\.venv\Scripts\Activate.ps1
```

Install project dependencies:

```bash
pip install -r requirements.txt
pip install -r backend/requirements.txt
```

### 4. Start the AI Engine API

From the repository root:

```bash
python -m uvicorn ai_engine_api.main:app --reload --host 127.0.0.1 --port 8000
```

API documentation:

`http://127.0.0.1:8000/docs`

### 5. Start the Frontend

Open another terminal:

```bash
cd frontend
npm ci
npm run dev
```

Open:

`http://localhost:5173`

### 6. Docker Deployment

The repository includes a Docker-based AI engine service:

```bash
docker compose up --build
```

The AI engine API is exposed on port `8000`.

> On Windows systems where application-control policies block native OR-Tools binaries, use the Docker/Linux runtime for full CP-SAT execution. Do not disable system security controls to work around this limitation.

---

## 📊 Verification and Engineering Evidence

The repository includes automated tests, validation reports and integration documentation.

Recorded evidence includes:

| Verification | Recorded Result |
|---|---|
| Production authentication tests | 13 / 13 passed |
| RBAC security tests | 30 / 30 passed |
| Frontend production build | Passed with zero TypeScript/build errors |
| Orchestrator regression suite | 14 / 14 passed |
| Resource optimization regression suite | 58 / 58 passed |
| Read-only live API probes | 16 / 16 returned HTTP 200 |
| Frontend secret scan | Zero detected secret hits in the audited frontend build |

These results come from the verification reports committed in this repository. Some security tests use isolated test databases and ephemeral tokens; they are not equivalent to a complete live production authentication audit.

### Verification Documents

- `MEDORA_FINAL_SYSTEM_VERIFICATION.md`
- `MEDORA_PHASE10_SECURITY_REPORT.md`
- `MEDORA_AUTH_MIGRATION_AND_REPORT.md`
- `MEDORA_DATABASE_SCHEMA_AUDIT.md`
- `MEDORA_AGENT_DASHBOARD_FIX_REPORT.md`
- `integration_contract/INTEGRATION_CONTRACT.md`

---

## ⭐ What Makes MEDORA Different?

| Conventional Approach | MEDORA Approach |
|---|---|
| Manual hospital search | Hospital intelligence and eligibility evaluation |
| Distance-only selection | Compatibility and distance-aware dispatch ranking |
| Independent patient assignment | Constraint-aware multi-patient optimization |
| Static recommendations | Dynamic reassessment and replanning |
| One model handles everything | Specialized agents coordinated through a workflow |
| Untracked decisions | Execution history and audit records |
| Unrestricted automation risk | Human-reviewed allocation recommendations |

---

## ⚠️ Current Limitations and Responsible Deployment

MEDORA is an engineering prototype and decision-support platform.

Current limitations include:

- Training and validation datasets are synthetic.
- Real hospital integrations and verified live capacity feeds are not established by synthetic demonstrations.
- Live authentication depends on completing the documented Supabase configuration and pending database migration.
- Browser-based end-to-end verification remains environment-dependent.
- Clinical, regulatory, privacy and operational validation are required before real-world deployment.

MEDORA must not be used as a substitute for qualified medical professionals, emergency dispatch authorities or verified hospital capacity systems.

---

## 🔮 Future Roadmap

- Integration with verified hospital information systems.
- Live hospital capacity and resource synchronization.
- Ambulance tracking and route intelligence.
- Improved real-time event processing.
- Expanded clinical and operational validation with authorized datasets.
- Production monitoring, observability and deployment.
- Stronger interoperability with emergency response infrastructure.

---

## 👥 Team

**Team Size: 2**

### Member 1 – AI Intelligence, ML and Multi-Agent Engineering

- AI agent development.
- ML model training and evaluation.
- Dispatch intelligence.
- Resource optimization.
- Workflow orchestration and dynamic replanning.

### Member 2 – Backend, Full-Stack and Integration Engineering

- PostgreSQL and Supabase database architecture.
- FastAPI backend and REST APIs.
- React dashboard.
- Authentication and role-based access.
- AI engine integration and system verification.

---

## 🌍 Project Vision

> **Every emergency deserves a coordinated response. Every resource deserves to be considered. Every critical decision deserves human oversight.**

MEDORA aims to transform fragmented emergency coordination into a connected, intelligent and resource-aware healthcare network.

**Built by Team MEDORA | MediFlow AI**
