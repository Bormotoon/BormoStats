-- Rollback WB search clusters, unified cluster mart, and SERP organic/ad columns.

ALTER TABLE raw_serp_positions DROP COLUMN IF EXISTS competitor_positions_json;
ALTER TABLE raw_serp_positions DROP COLUMN IF EXISTS is_promoted;
ALTER TABLE raw_serp_positions DROP COLUMN IF EXISTS ad_position;
ALTER TABLE raw_serp_positions DROP COLUMN IF EXISTS organic_position;
DROP TABLE IF EXISTS mrt_ad_cluster_stats;
DROP TABLE IF EXISTS raw_wb_ad_clusters_daily;
