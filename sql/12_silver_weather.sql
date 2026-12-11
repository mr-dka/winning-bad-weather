-- One row per local hour at Central Park, merged so a re-run only touches hours whose values changed.
-- Precipitation: latest routine (FM15) report per UTC hour. Special (FM16) reports repeat an accumulation
-- already counted, so they are ignored. Hours with reports but no routine precipitation are dry.
MERGE INTO silver.weather_hour AS t
USING (
    WITH reports AS (
        SELECT try_strptime(DATE, '%Y-%m-%dT%H:%M:%S') AS ts,
               NULLIF(temperature, '')::DOUBLE AS temp_c,
               CASE WHEN precipitation_Report_Type = 'FM15'
                    THEN NULLIF(precipitation, '')::DOUBLE END AS routine_precip
        FROM bronze.weather_ghcnh
    ),
    utc_hours AS (
        SELECT date_trunc('hour', ts) AS hour_utc,
               coalesce(arg_max(routine_precip, ts) FILTER (WHERE routine_precip IS NOT NULL), 0) AS precip_mm,
               avg(temp_c) AS temp_c,
               count(*) AS n_reports,
               count(routine_precip) AS n_routine
        FROM reports
        WHERE ts IS NOT NULL
        GROUP BY 1
    )
    -- the repeated local hour when daylight saving ends holds two UTC hours
    SELECT timezone('America/New_York', timezone('UTC', hour_utc)) AS hour_local,
           count(*) AS utc_hours,
           sum(precip_mm) AS precip_mm,
           avg(temp_c) AS temp_c,
           sum(n_reports) AS n_reports,
           sum(n_routine) AS n_routine_precip_reports
    FROM utc_hours
    GROUP BY 1
) AS s
ON t.hour_local = s.hour_local
WHEN MATCHED AND (t.precip_mm IS DISTINCT FROM s.precip_mm
                  OR t.temp_c IS DISTINCT FROM s.temp_c
                  OR t.n_reports IS DISTINCT FROM s.n_reports) THEN
    UPDATE SET utc_hours = s.utc_hours, precip_mm = s.precip_mm, temp_c = s.temp_c,
               n_reports = s.n_reports, n_routine_precip_reports = s.n_routine_precip_reports, built_at = now()
WHEN NOT MATCHED THEN
    INSERT (hour_local, utc_hours, precip_mm, temp_c, n_reports, n_routine_precip_reports, built_at)
    VALUES (s.hour_local, s.utc_hours, s.precip_mm, s.temp_c, s.n_reports, s.n_routine_precip_reports, now());
