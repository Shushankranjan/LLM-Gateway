-- Never recreate an expired monthly counter with a negative adjustment.
if redis.call('EXISTS', KEYS[1]) == 1 then
    return redis.call('INCRBY', KEYS[1], ARGV[1])
end
return 0
