-- Calibration version selection and switch ledger.
-- The active pointer is a single row; switches are recorded with their outcome so
-- a failed switch can be audited while the previous active version stays in place.
CREATE TABLE IF NOT EXISTS calibration_version_state (
    id integer PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    active_version text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT calibration_version_known CHECK (active_version IN (
        'pooled_rear_slope', 'unified_common_slope',
        'separate_zone_slopes', 'legacy_helmert_ridge'
    ))
);

INSERT INTO calibration_version_state (id, active_version)
VALUES (1, 'pooled_rear_slope')
ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS calibration_version_switches (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    from_version text,
    to_version text NOT NULL,
    ok boolean NOT NULL,
    reason_code text,
    detail text,
    delivered_zones jsonb,
    review_zones jsonb,
    actor_id uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS calibration_switches_recent
    ON calibration_version_switches (created_at DESC, id DESC);
