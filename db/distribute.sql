-- Cluster/zone settings and data placement for the 4-node cluster.
-- Run after schema.sql (and after seed.sql so the splits have data).
USE bank;

-- Every range keeps 3 replicas (Raft group of 3): any single node can fail
-- and every range still has a majority (2 of 3).
ALTER DATABASE bank CONFIGURE ZONE USING num_replicas = 3;

-- Demo setting: declare a stopped node dead after 1m15s (the minimum; the
-- default is 5m) so up-replication onto the surviving nodes is visible.
SET CLUSTER SETTING server.time_until_store_dead = '1m15s';
-- Use the v23.1 SHOW RANGES output (with lease_holder in WITH DETAILS).
SET CLUSTER SETTING sql.show_ranges_deprecated_behavior.enabled = false;

-- A fresh table is a single range, so one node would hold the leaseholder
-- and serve every read/write. Pre-split the random-UUID key space into 8
-- ranges per table and scatter them so leaseholders spread over all nodes.
ALTER TABLE accounts SPLIT AT VALUES
  ('20000000-0000-0000-0000-000000000000'::UUID), ('40000000-0000-0000-0000-000000000000'::UUID),
  ('60000000-0000-0000-0000-000000000000'::UUID), ('80000000-0000-0000-0000-000000000000'::UUID),
  ('a0000000-0000-0000-0000-000000000000'::UUID), ('c0000000-0000-0000-0000-000000000000'::UUID),
  ('e0000000-0000-0000-0000-000000000000'::UUID);
ALTER TABLE transfers SPLIT AT VALUES
  ('20000000-0000-0000-0000-000000000000'::UUID), ('40000000-0000-0000-0000-000000000000'::UUID),
  ('60000000-0000-0000-0000-000000000000'::UUID), ('80000000-0000-0000-0000-000000000000'::UUID),
  ('a0000000-0000-0000-0000-000000000000'::UUID), ('c0000000-0000-0000-0000-000000000000'::UUID),
  ('e0000000-0000-0000-0000-000000000000'::UUID);
ALTER TABLE ledger_entries SPLIT AT VALUES
  ('20000000-0000-0000-0000-000000000000'::UUID), ('40000000-0000-0000-0000-000000000000'::UUID),
  ('60000000-0000-0000-0000-000000000000'::UUID), ('80000000-0000-0000-0000-000000000000'::UUID),
  ('a0000000-0000-0000-0000-000000000000'::UUID), ('c0000000-0000-0000-0000-000000000000'::UUID),
  ('e0000000-0000-0000-0000-000000000000'::UUID);

ALTER TABLE accounts SCATTER;
ALTER TABLE transfers SCATTER;
ALTER TABLE ledger_entries SCATTER;
