"""Persistent calibration version pointer and switch ledger."""


def get_state(conn):
    return conn.execute(
        "SELECT id, active_version, updated_at FROM calibration_version_state WHERE id=1"
    ).fetchone()


def set_active(conn, version):
    return conn.execute(
        """INSERT INTO calibration_version_state (id, active_version, updated_at)
        VALUES (1, %s, now())
        ON CONFLICT (id) DO UPDATE SET active_version = EXCLUDED.active_version,
                                       updated_at = now()
        RETURNING id, active_version, updated_at""",
        (version,),
    ).fetchone()


def record_switch(conn, *, from_version, to_version, ok, reason_code=None, detail=None,
                  delivered_zones=None, review_zones=None, actor_id=None):
    from psycopg.types.json import Jsonb

    return conn.execute(
        """INSERT INTO calibration_version_switches
           (from_version, to_version, ok, reason_code, detail,
            delivered_zones, review_zones, actor_id)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
           RETURNING id, from_version, to_version, ok, reason_code, detail,
                     delivered_zones, review_zones, actor_id, created_at""",
        (from_version, to_version, ok, reason_code, detail,
         Jsonb(delivered_zones) if delivered_zones is not None else None,
         Jsonb(review_zones) if review_zones is not None else None,
         actor_id),
    ).fetchone()


def recent_switches(conn, limit=20):
    return conn.execute(
        """SELECT s.id, s.from_version, s.to_version, s.ok, s.reason_code, s.detail,
                  s.delivered_zones, s.review_zones, s.created_at,
                  u.username AS actor
           FROM calibration_version_switches s
           LEFT JOIN users u ON u.id = s.actor_id
           ORDER BY s.id DESC LIMIT %s""",
        (limit,),
    ).fetchall()
