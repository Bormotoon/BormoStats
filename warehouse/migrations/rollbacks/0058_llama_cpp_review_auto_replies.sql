ALTER TABLE dim_review_settings
    DROP COLUMN IF EXISTS text_mode_5,
    DROP COLUMN IF EXISTS text_mode_4,
    DROP COLUMN IF EXISTS text_mode_3,
    DROP COLUMN IF EXISTS text_mode_2,
    DROP COLUMN IF EXISTS text_mode_1,
    DROP COLUMN IF EXISTS auto_with_text_enabled,
    DROP COLUMN IF EXISTS llama_cpp_enabled;
