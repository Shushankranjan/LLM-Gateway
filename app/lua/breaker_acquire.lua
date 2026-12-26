if redis.call('EXISTS', KEYS[2]) == 1 then return 0 end
if tonumber(redis.call('GET', KEYS[1]) or '0') >= tonumber(ARGV[1]) then
    if redis.call('SET', KEYS[3], ARGV[2], 'NX', 'PX', ARGV[3]) then return 2 end
    return 0
end
return 1
