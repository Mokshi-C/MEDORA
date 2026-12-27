# MediFlow Phase 1 — synthetic dataset preparation

All records in this package are synthetic. They are not real hospital records, and do not establish clinical suitability or real-world model accuracy. Resource availability is simulated scenario state, not confirmed real-time availability.

## Dataset summary
- Hospitals: 50; IDs remain H001–H050.
- Period: 2025-01-01 00:00:00+00:00 through 2025-06-29 23:00:00+00:00 UTC; 4,320 hours per hospital.
- `datasets/synthetic_hospital_master.csv` — 50 rows; columns: hospital_id, hospital_name, hospital_type, offers_cardiology, offers_neurology, offers_trauma_care, offers_orthopaedics, offers_emergency_care, offers_critical_care, city, state, latitude, longitude, address, total_bed_capacity, general_bed_capacity, icu_bed_capacity, emergency_bed_capacity, ventilator_capacity, hospital_contact, operating_status, is_synthetic.
- `datasets/synthetic_bed_occupancy.csv` — 216,000 rows; columns: hospital_id, timestamp, hospital_type, total_general_beds, operational_general_beds, occupied_general_beds, available_general_beds, total_icu_beds, operational_icu_beds, occupied_icu_beds, available_icu_beds, reserved_beds, blocked_beds, emergency_ward_occupancy, day_of_week, hour, is_weekend, is_synthetic.
- `datasets/synthetic_emergency_demand.csv` — 216,000 rows; columns: hospital_id, timestamp, emergency_arrivals, cardiac_cases, trauma_cases, respiratory_cases, neurological_cases, other_emergency_cases, previous_hour_arrivals, previous_3_hour_arrivals, previous_24_hour_arrivals, day_of_week, hour, is_weekend, is_synthetic.
- `datasets/synthetic_hospital_resource_availability.csv` — 216,000 rows; columns: timestamp, hospital_id, operational_status, available_general_beds, available_icu_beds, available_emergency_beds, available_ventilators, total_ventilators, cardiologists_on_duty, neurologists_on_duty, orthopaedic_specialists_on_duty, trauma_specialists_on_duty, emergency_doctors_on_duty, nurses_on_duty, emergency_teams_available, resource_status, data_source, is_synthetic.

## Specialization rules
Every hospital offers emergency care. Community hospitals have emergency care plus 0–2 optional specialties; Regional hospitals have emergency care plus 2–4; Tertiary hospitals have emergency care plus 4–5. Unsupported specialists are zero on every hourly row.

## Operating and resource rules
`operating_status` is shared from the master to hourly resource rows. Operational hospitals use normal simulated availability. Temporarily Limited hospitals have each allocatable bed, equipment, and staffing count restricted to at most 50% of its normal simulated value/capacity. Completely Unavailable hospitals have zero allocatable beds, ventilators, on-duty staff, and emergency teams; `total_ventilators` remains a capacity field, not allocatable inventory. Resource status is Available/Limited/Critical/Unavailable. The `available_general_beds` and `available_icu_beds` columns in `synthetic_bed_occupancy.csv` mean simulated occupancy availability before extra dispatch restrictions. The same-named columns in `synthetic_hospital_resource_availability.csv` mean dispatchable availability after operating-status restrictions. Operational hospitals match the occupancy dataset exactly; Temporarily Limited hospitals are capped at 50% of the corresponding occupancy availability; Completely Unavailable hospitals have zero dispatchable beds. Example: 20 available general beds in occupancy can mean only 10 dispatchable general beds in the resource feed for a Temporarily Limited hospital. The same rule applies to ICU beds.

## Validation
`reports/validation_report.json` is written only after validation; a failed run writes an explicit FAIL report and exits nonzero. Checks cover schemas, mandatory values, synthetic labels, ID uniqueness and joins, complete hourly coverage, duplicate keys, capacity accounting, specialty scope, specialty-to-staff consistency, operating-status restrictions, Operational bed equality with occupancy, Temporarily Limited bed availability at no more than half of occupancy availability, zero allocation for Completely Unavailable hospitals, and nonnegative/within-physical-capacity resources.

Validation result for this run: **PASS**.

## XGBoost training pipeline
- general_beds: MAE 1.2360, RMSE 1.7265, R2 0.9995; baseline MAE 1.2160.
- icu_beds: MAE 0.1706, RMSE 0.3165, R2 0.9989; baseline MAE 0.1201.
- emergency_demand: MAE 2.8497, RMSE 3.7042, R2 0.7928; baseline MAE 3.1262.
Evaluation and baseline details are in `reports/metrics.json`; tuning comparisons are in `reports/tuning_results.json`. Scores are synthetic-only.

## Run commands
Install dataset dependencies: `python -m pip install numpy pandas`. For full XGBoost training also install `scikit-learn xgboost joblib`.

Dataset-only Phase 1: `python "mediflow_synthetic_pipeline (4).py" --dataset-only --output-dir mediflow_phase1_output`

Full existing pipeline: `python "mediflow_synthetic_pipeline (4).py" --output-dir mediflow_output`

In dataset-only mode, no models or prediction files are fitted or exported. Seed is 20261225.
