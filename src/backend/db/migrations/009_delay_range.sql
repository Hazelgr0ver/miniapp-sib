ALTER TABLE trading_settings
ADD COLUMN IF NOT EXISTS delay_enabled TEXT NOT NULL DEFAULT '0';

ALTER TABLE trading_settings
ADD COLUMN IF NOT EXISTS delay_min TEXT NOT NULL DEFAULT '1';

ALTER TABLE trading_settings
ADD COLUMN IF NOT EXISTS delay_max TEXT NOT NULL DEFAULT '2';

ALTER TABLE trading_settings
ADD COLUMN IF NOT EXISTS default_delay_enabled TEXT NOT NULL DEFAULT '0';

ALTER TABLE trading_settings
ADD COLUMN IF NOT EXISTS default_delay_min TEXT NOT NULL DEFAULT '1';

ALTER TABLE trading_settings
ADD COLUMN IF NOT EXISTS default_delay_max TEXT NOT NULL DEFAULT '2';

UPDATE trading_settings
SET
    delay_min = COALESCE(NULLIF(delay_seconds, ''), '0'),
    delay_max = COALESCE(NULLIF(delay_seconds, ''), '0'),
    default_delay_min = COALESCE(NULLIF(default_delay, ''), '0'),
    default_delay_max = COALESCE(NULLIF(default_delay, ''), '0'),
    delay_enabled = CASE
        WHEN mode = 'params_current'
            AND COALESCE(NULLIF(delay_seconds, ''), '0') NOT IN ('0', '0.0', '0.00', '0.000', '0.0000')
            THEN '1'
        ELSE '0'
    END,
    default_delay_enabled = CASE
        WHEN default_mode = 'params_current'
            AND COALESCE(NULLIF(default_delay, ''), '0') NOT IN ('0', '0.0', '0.00', '0.000', '0.0000')
            THEN '1'
        ELSE '0'
    END;
