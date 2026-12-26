if ARGV[1] ~= '' then
    -- Only the owner of the current half-open trial may change its state.
    if redis.call('GET', KEYS[3]) ~= ARGV[1] then return 0 end
    redis.call('DEL', KEYS[3])
elseif redis.call('EXISTS', KEYS[2]) == 1
    or redis.call('EXISTS', KEYS[3]) == 1
    or tonumber(redis.call('GET', KEYS[1]) or '0') >= tonumber(ARGV[3]) then
    -- Ignore late completions from requests admitted before the circuit opened.
    return 0
end
if ARGV[2] == 'success' then
    redis.call('DEL', KEYS[1], KEYS[2])
elseif ARGV[2] == 'failure' then
    local count = redis.call('INCR', KEYS[1])
    if ARGV[1] ~= '' or count >= tonumber(ARGV[3]) then
        redis.call('SET', KEYS[1], ARGV[3])
        redis.call('SET', KEYS[2], '1', 'PX', ARGV[4])
    end
elseif ARGV[1] ~= '' then
    -- A rejected/cancelled trial is inconclusive; cool off before another trial.
    redis.call('SET', KEYS[2], '1', 'PX', ARGV[4])
end
return 1
