import os
import psycopg2
from psycopg2.extras import execute_values


def get_conn():
    return psycopg2.connect(
        host=os.getenv("PGHOST", "localhost"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE", "roda_db"),
        user=os.getenv("PGUSER", "roda"),
        password=os.getenv("PGPASSWORD", "roda123"),
    )


def upsert_market_data(conn, rows):
    dedup = {}
    for r in rows:
        k = r.get("external_id")
        if not k:
            continue
        dedup[k] = r  

    rows = list(dedup.values())
    if not rows:
        return

    sql = """
    INSERT INTO market_data (
        external_id, source, title, price, vehicle_type, location_raw,
        lat, lon, neighborhood, city, temperature_avg, rainfall_mm,
        demand_score, competitiveness_score, opportunity_flag,
        extraction_date, enrichment_date
    )
    VALUES %s
    ON CONFLICT (external_id)
    DO UPDATE SET
        source = EXCLUDED.source,
        title = EXCLUDED.title,
        price = EXCLUDED.price,
        vehicle_type = EXCLUDED.vehicle_type,
        location_raw = EXCLUDED.location_raw,
        lat = EXCLUDED.lat,
        lon = EXCLUDED.lon,
        neighborhood = EXCLUDED.neighborhood,
        city = EXCLUDED.city,
        temperature_avg = EXCLUDED.temperature_avg,
        rainfall_mm = EXCLUDED.rainfall_mm,
        demand_score = EXCLUDED.demand_score,
        competitiveness_score = EXCLUDED.competitiveness_score,
        opportunity_flag = EXCLUDED.opportunity_flag,
        extraction_date = EXCLUDED.extraction_date,
        enrichment_date = EXCLUDED.enrichment_date,
        updated_at = NOW();
    """

    values = [
        (
            r.get("external_id"),
            r.get("source"),
            r.get("title"),
            r.get("price"),
            r.get("vehicle_type"),
            r.get("location_raw"),
            r.get("lat"),
            r.get("lon"),
            r.get("neighborhood"),
            r.get("city"),
            r.get("temperature_avg"),
            r.get("rainfall_mm"),
            r.get("demand_score"),
            r.get("competitiveness_score"),
            r.get("opportunity_flag"),
            r.get("extraction_date"),
            r.get("enrichment_date"),
        )
        for r in rows
    ]

    with conn.cursor() as cur:
        execute_values(cur, sql, values, page_size=200)
    conn.commit()


def insert_pipeline_log(conn, execution_id, service, status, processed, failed, duration_seconds, metrics=None, error_details=None):
    sql = """
    INSERT INTO pipeline_logs (
        execution_id, service, status, records_processed, records_failed, duration_seconds, metrics, error_details
    )
    VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb);
    """
    with conn.cursor() as cur:
        cur.execute(
            sql,
            (
                execution_id,
                service,
                status,
                processed,
                failed,
                duration_seconds,
                metrics,
                error_details,
            ),
        )
    conn.commit()
