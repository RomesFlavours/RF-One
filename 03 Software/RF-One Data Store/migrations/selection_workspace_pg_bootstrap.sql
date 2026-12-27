-- Frozen PostgreSQL bootstrap of the shared Selection workspace tables.
-- Source: rfone_data_store/selection/workspace_models.py at 5097d618.
-- These fourteen tables were historically provisioned by Selection outside
-- Alembic. Reproduce that prerequisite for an empty PostgreSQL database
-- just after r9a120261113 and before t9e120261113; do not change history.
-- restaurant_id/planned_role_id on positions are intentionally absent:
-- h1f120261203 adds them and their named constraints later.
-- Nothing is seeded or updated. Other Selection-service-specific tables
-- remain the responsibility of its existing explicit provision command.
CREATE TABLE selection_candidate_accounts (
	id SERIAL NOT NULL,
	email VARCHAR(320) NOT NULL,
	full_name VARCHAR(255) NOT NULL,
	password_hash VARCHAR(255) NOT NULL,
	status VARCHAR(32) NOT NULL,
	email_verified_at TIMESTAMP WITHOUT TIME ZONE,
	phone VARCHAR(32),
	phone_verified_at TIMESTAMP WITHOUT TIME ZONE,
	failed_login_count INTEGER NOT NULL,
	locked_until TIMESTAMP WITHOUT TIME ZONE,
	last_login_at TIMESTAMP WITHOUT TIME ZONE,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (email)
);

CREATE TABLE selection_workspace_positions (
	id SERIAL NOT NULL,
	title VARCHAR(200) NOT NULL,
	role_code VARCHAR(64) NOT NULL,
	location_label VARCHAR(200) NOT NULL,
	description TEXT NOT NULL,
	timezone VARCHAR(64) NOT NULL,
	status VARCHAR(16) NOT NULL,
	headcount INTEGER NOT NULL,
	job_ad_en TEXT NOT NULL,
	questions_json TEXT NOT NULL,
	approved_job_ad_en TEXT,
	approved_questions_json TEXT,
	manager_account_id INTEGER NOT NULL,
	created_by_account_id INTEGER NOT NULL,
	requirement_set_id INTEGER NOT NULL,
	approved_snapshot_id INTEGER,
	approved_by_account_id INTEGER,
	approved_at TIMESTAMP WITHOUT TIME ZONE,
	public_token VARCHAR(64) NOT NULL,
	organization_context_json TEXT NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	closed_at TIMESTAMP WITHOUT TIME ZONE,
	PRIMARY KEY (id),
	FOREIGN KEY(manager_account_id) REFERENCES rfone_accounts (id),
	FOREIGN KEY(created_by_account_id) REFERENCES rfone_accounts (id),
	FOREIGN KEY(requirement_set_id) REFERENCES requirement_sets (id),
	FOREIGN KEY(approved_snapshot_id) REFERENCES requirement_set_snapshots (id),
	UNIQUE (public_token)
);
CREATE INDEX ix_selection_workspace_positions_manager_account_id ON selection_workspace_positions (manager_account_id);

CREATE TABLE selection_workspace_company_profile (
	id SERIAL NOT NULL,
	text TEXT NOT NULL,
	updated_by_name VARCHAR(255),
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id)
);

CREATE TABLE selection_candidate_email_codes (
	id SERIAL NOT NULL,
	candidate_account_id INTEGER NOT NULL,
	code_hmac VARCHAR(64) NOT NULL,
	channel VARCHAR(8) NOT NULL,
	target VARCHAR(320),
	request_ip VARCHAR(64),
	attempts_used INTEGER NOT NULL,
	expires_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	consumed_at TIMESTAMP WITHOUT TIME ZONE,
	invalidated_at TIMESTAMP WITHOUT TIME ZONE,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(candidate_account_id) REFERENCES selection_candidate_accounts (id)
);
CREATE INDEX ix_selection_candidate_email_codes_candidate_account_id ON selection_candidate_email_codes (candidate_account_id);

CREATE TABLE selection_workspace_position_candidates (
	id SERIAL NOT NULL,
	position_id INTEGER NOT NULL,
	application_id INTEGER NOT NULL,
	candidate_id INTEGER NOT NULL,
	candidate_account_id INTEGER,
	channel VARCHAR(32) NOT NULL,
	added_by_account_id INTEGER,
	declared_name VARCHAR(255),
	declared_email VARCHAR(255),
	declared_phone VARCHAR(64),
	import_note TEXT,
	added_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_sel_ws_pc_position_application UNIQUE (position_id, application_id),
	FOREIGN KEY(position_id) REFERENCES selection_workspace_positions (id),
	FOREIGN KEY(application_id) REFERENCES applications (id),
	FOREIGN KEY(candidate_id) REFERENCES candidates (id),
	FOREIGN KEY(candidate_account_id) REFERENCES selection_candidate_accounts (id)
);
CREATE INDEX ix_selection_workspace_position_candidates_candidate_account_id ON selection_workspace_position_candidates (candidate_account_id);
CREATE INDEX ix_selection_workspace_position_candidates_position_id ON selection_workspace_position_candidates (position_id);

CREATE TABLE selection_workspace_events (
	id SERIAL NOT NULL,
	position_id INTEGER NOT NULL,
	position_candidate_id INTEGER,
	kind VARCHAR(48) NOT NULL,
	detail TEXT NOT NULL,
	actor_account_id INTEGER,
	actor_name VARCHAR(255) NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(position_id) REFERENCES selection_workspace_positions (id)
);
CREATE INDEX ix_selection_workspace_events_position_id ON selection_workspace_events (position_id);

CREATE TABLE selection_workspace_position_drafts (
	id SERIAL NOT NULL,
	position_id INTEGER NOT NULL,
	payload_json TEXT NOT NULL,
	provider_label VARCHAR(200),
	status VARCHAR(16) NOT NULL,
	created_by_account_id INTEGER NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(position_id) REFERENCES selection_workspace_positions (id)
);
CREATE INDEX ix_selection_workspace_position_drafts_position_id ON selection_workspace_position_drafts (position_id);

CREATE TABLE selection_workspace_candidate_applications (
	id SERIAL NOT NULL,
	position_candidate_id INTEGER NOT NULL,
	token VARCHAR(64) NOT NULL,
	status VARCHAR(16) NOT NULL,
	questions_json TEXT NOT NULL,
	consent_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	submitted_at TIMESTAMP WITHOUT TIME ZONE,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (position_candidate_id),
	FOREIGN KEY(position_candidate_id) REFERENCES selection_workspace_position_candidates (id),
	UNIQUE (token)
);

CREATE TABLE selection_workspace_proposals (
	id SERIAL NOT NULL,
	position_candidate_id INTEGER NOT NULL,
	snapshot_id INTEGER NOT NULL,
	fit_assessment_id INTEGER,
	source VARCHAR(16) NOT NULL,
	group_code VARCHAR(32) NOT NULL,
	payload_json TEXT NOT NULL,
	provider_label VARCHAR(200),
	is_current BOOLEAN NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(position_candidate_id) REFERENCES selection_workspace_position_candidates (id)
);
CREATE INDEX ix_selection_workspace_proposals_position_candidate_id ON selection_workspace_proposals (position_candidate_id);

CREATE TABLE selection_workspace_decisions (
	id SERIAL NOT NULL,
	position_candidate_id INTEGER NOT NULL,
	decision VARCHAR(16) NOT NULL,
	reason_code VARCHAR(64),
	note TEXT,
	proposal_group VARCHAR(32),
	proposal_source VARCHAR(16),
	differs_from_proposal BOOLEAN NOT NULL,
	actor_account_id INTEGER NOT NULL,
	actor_name VARCHAR(255) NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(position_candidate_id) REFERENCES selection_workspace_position_candidates (id)
);
CREATE INDEX ix_selection_workspace_decisions_position_candidate_id ON selection_workspace_decisions (position_candidate_id);

CREATE TABLE selection_workspace_appointments (
	id SERIAL NOT NULL,
	position_candidate_id INTEGER NOT NULL,
	kind VARCHAR(16) NOT NULL,
	starts_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	duration_min INTEGER NOT NULL,
	place VARCHAR(255),
	note TEXT,
	status VARCHAR(16) NOT NULL,
	booked_by VARCHAR(16) NOT NULL,
	created_by_account_id INTEGER,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(position_candidate_id) REFERENCES selection_workspace_position_candidates (id)
);
CREATE INDEX ix_selection_workspace_appointments_position_candidate_id ON selection_workspace_appointments (position_candidate_id);

CREATE TABLE selection_workspace_slot_offers (
	id SERIAL NOT NULL,
	position_candidate_id INTEGER NOT NULL,
	token VARCHAR(64) NOT NULL,
	kind VARCHAR(16) NOT NULL,
	slots_json TEXT NOT NULL,
	duration_min INTEGER NOT NULL,
	place VARCHAR(255),
	status VARCHAR(16) NOT NULL,
	appointment_id INTEGER,
	created_by_account_id INTEGER NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(position_candidate_id) REFERENCES selection_workspace_position_candidates (id),
	UNIQUE (token)
);
CREATE INDEX ix_selection_workspace_slot_offers_position_candidate_id ON selection_workspace_slot_offers (position_candidate_id);

CREATE TABLE selection_workspace_messages (
	id SERIAL NOT NULL,
	position_candidate_id INTEGER NOT NULL,
	kind VARCHAR(16) NOT NULL,
	body TEXT NOT NULL,
	source VARCHAR(16) NOT NULL,
	status VARCHAR(16) NOT NULL,
	approved_by_name VARCHAR(255),
	approved_at TIMESTAMP WITHOUT TIME ZONE,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(position_candidate_id) REFERENCES selection_workspace_position_candidates (id)
);
CREATE INDEX ix_selection_workspace_messages_position_candidate_id ON selection_workspace_messages (position_candidate_id);

CREATE TABLE selection_workspace_answers (
	id SERIAL NOT NULL,
	candidate_application_id INTEGER NOT NULL,
	question_index INTEGER NOT NULL,
	question_text TEXT NOT NULL,
	question_source VARCHAR(16) NOT NULL,
	answer_text TEXT NOT NULL,
	input_mode VARCHAR(8) NOT NULL,
	answered_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_sel_ws_answer_application_question UNIQUE (candidate_application_id, question_index),
	FOREIGN KEY(candidate_application_id) REFERENCES selection_workspace_candidate_applications (id)
);
CREATE INDEX ix_selection_workspace_answers_candidate_application_id ON selection_workspace_answers (candidate_application_id);

