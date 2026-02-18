-- Tabla principal de mercado
CREATE TABLE IF NOT EXISTS market_data (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    external_id VARCHAR(255) UNIQUE,
    source VARCHAR(100) NOT NULL,

    -- Datos extraídos
    title TEXT,
    price DECIMAL(10,2),
    vehicle_type VARCHAR(50),
    location_raw TEXT,

    -- Datos enriquecidos
    lat DECIMAL(9,6),
    lon DECIMAL(9,6),
    neighborhood VARCHAR(255),
    city VARCHAR(100),
    temperature_avg DECIMAL(5,2),
    rainfall_mm DECIMAL(6,2),

    -- Scoring
    demand_score DECIMAL(5,2),
    competitiveness_score DECIMAL(5,2),
    opportunity_flag BOOLEAN,

    -- Metadata
    extraction_date TIMESTAMP,
    enrichment_date TIMESTAMP,
    last_sync_date TIMESTAMP,
    sync_version INTEGER DEFAULT 1,
    data_hash VARCHAR(64),

    created_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP DEFAULT NOW()
);

-- Tabla analytics (segunda fuente para sync bidireccional)
CREATE TABLE IF NOT EXISTS market_data_analytics (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    external_id VARCHAR(255) UNIQUE,
    source VARCHAR(100) NOT NULL,

    title TEXT,
    price DECIMAL(10,2),
    vehicle_type VARCHAR(50),
    location_raw TEXT,

    lat DECIMAL(9,6),
    lon DECIMAL(9,6),
    neighborhood VARCHAR(255),
    city VARCHAR(100),
    temperature_avg DECIMAL(5,2),
    rainfall_mm DECIMAL(6,2),

    demand_score DECIMAL(5,2),
    competitiveness_score DECIMAL(5,2),
    opportunity_flag BOOLEAN,

    extraction_date TIMESTAMP,
    enrichment_date TIMESTAMP,
    last_sync_date TIMESTAMP,
    sync_version INTEGER DEFAULT 1,
    data_hash VARCHAR(64),

    created_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP DEFAULT NOW()
);

-- Tabla de estado de sincronización
CREATE TABLE IF NOT EXISTS sync_state (
    id SERIAL PRIMARY KEY,
    source VARCHAR(100) NOT NULL,
    last_sync_timestamp TIMESTAMP,
    records_synced INTEGER DEFAULT 0,
    conflicts_detected INTEGER DEFAULT 0,
    status VARCHAR(50),
    created_at TIMESTAMP DEFAULT NOW()
);

-- Tabla logs del pipeline
CREATE TABLE IF NOT EXISTS pipeline_logs (
    id SERIAL PRIMARY KEY,
    execution_id UUID NOT NULL,
    service VARCHAR(50),
    status VARCHAR(50),
    records_processed INTEGER,
    records_failed INTEGER,
    duration_seconds FLOAT,
    error_details JSONB,
    metrics JSONB,
    created_at TIMESTAMP DEFAULT NOW()
);

-- Tabla conflictos de sincronización
CREATE TABLE IF NOT EXISTS sync_conflicts (
    id SERIAL PRIMARY KEY,
    record_id VARCHAR(255),
    source_a JSONB,
    source_b JSONB,
    resolution_strategy VARCHAR(50),
    resolved BOOLEAN DEFAULT FALSE,
    resolution_notes TEXT,
    created_at TIMESTAMP DEFAULT NOW()
);

-- Dead letter queue para conflictos irresolubles
CREATE TABLE IF NOT EXISTS sync_dlq (
    id SERIAL PRIMARY KEY,
    record_id VARCHAR(255),
    payload JSONB,
    error_reason TEXT,
    retry_count INTEGER DEFAULT 0,
    last_retry_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT NOW()
);

-- Índices para market_data
CREATE INDEX IF NOT EXISTS idx_market_data_location
    ON market_data(city, neighborhood);

CREATE INDEX IF NOT EXISTS idx_market_data_score
    ON market_data(demand_score DESC);

CREATE INDEX IF NOT EXISTS idx_market_data_updated
    ON market_data(updated_at);

CREATE INDEX IF NOT EXISTS idx_market_data_external_id
    ON market_data(external_id);

-- Índices para market_data_analytics
CREATE INDEX IF NOT EXISTS idx_analytics_location
    ON market_data_analytics(city, neighborhood);

CREATE INDEX IF NOT EXISTS idx_analytics_updated
    ON market_data_analytics(updated_at);

-- Índices para pipeline_logs
CREATE INDEX IF NOT EXISTS idx_pipeline_logs_execution
    ON pipeline_logs(execution_id);

CREATE INDEX IF NOT EXISTS idx_pipeline_logs_service
    ON pipeline_logs(service, created_at DESC);

-- Índices para sync_conflicts
CREATE INDEX IF NOT EXISTS idx_sync_conflicts_unresolved
    ON sync_conflicts(resolved)
    WHERE NOT resolved;

CREATE INDEX IF NOT EXISTS idx_sync_conflicts_record
    ON sync_conflicts(record_id);
