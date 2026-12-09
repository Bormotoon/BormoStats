ALTER TABLE dim_review_settings
    ADD COLUMN IF NOT EXISTS llama_cpp_enabled UInt8 DEFAULT 0 AFTER auto_enabled,
    ADD COLUMN IF NOT EXISTS auto_with_text_enabled UInt8 DEFAULT 0 AFTER llama_cpp_enabled,
    ADD COLUMN IF NOT EXISTS text_mode_1 LowCardinality(String) DEFAULT 'off' AFTER mode_5,
    ADD COLUMN IF NOT EXISTS text_mode_2 LowCardinality(String) DEFAULT 'off' AFTER text_mode_1,
    ADD COLUMN IF NOT EXISTS text_mode_3 LowCardinality(String) DEFAULT 'off' AFTER text_mode_2,
    ADD COLUMN IF NOT EXISTS text_mode_4 LowCardinality(String) DEFAULT 'off' AFTER text_mode_3,
    ADD COLUMN IF NOT EXISTS text_mode_5 LowCardinality(String) DEFAULT 'off' AFTER text_mode_4;
