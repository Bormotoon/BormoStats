-- Rollback double ABC (margin), ROI/GMROI columns on mrt_abc_xyz_analysis and dim_product_notes.

DROP TABLE IF EXISTS dim_product_notes;

ALTER TABLE mrt_abc_xyz_analysis
    DROP COLUMN IF EXISTS turnover_days,
    DROP COLUMN IF EXISTS gmroi,
    DROP COLUMN IF EXISTS roi_pct,
    DROP COLUMN IF EXISTS net_profit_60d,
    DROP COLUMN IF EXISTS cogs_60d,
    DROP COLUMN IF EXISTS stock_cost_rub,
    DROP COLUMN IF EXISTS stock_qty,
    DROP COLUMN IF EXISTS abc_margin_class,
    DROP COLUMN IF EXISTS margin_cum_share_pct,
    DROP COLUMN IF EXISTS margin_share_pct,
    DROP COLUMN IF EXISTS margin_60d;
