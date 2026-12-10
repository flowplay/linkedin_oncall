-- -----------------------------------------------------
-- Update to Table `team`
-- -----------------------------------------------------

-- MySQL has no `ADD COLUMN IF NOT EXISTS`, so check information_schema
-- to keep this update safe to run more than once.
SET @stmt = (
  SELECT IF(COUNT(*) = 0,
    'ALTER TABLE `team` ADD COLUMN `slack_channel_notifications` VARCHAR(255)',
    'DO 0')
  FROM information_schema.columns
  WHERE table_schema = DATABASE()
    AND table_name = 'team'
    AND column_name = 'slack_channel_notifications'
);
PREPARE update_stmt FROM @stmt;
EXECUTE update_stmt;
DEALLOCATE PREPARE update_stmt;
