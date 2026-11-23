"""Append a revision and advance its source-bound two-bar snapshot atomically."""

PUBLISH_CANDLE = """
local session, instrument, environment, timestamp, encoded = unpack(ARGV, 1, 5)
local old = redis.call('HMGET', KEYS[2], 'continuity', 'instrument', 'environment',
                       'cursor', 't', 'current', 'previous')
local same = old[1] == session and old[2] == instrument and old[3] == environment
local args = {'XADD', KEYS[1]}
if tonumber(ARGV[6]) > 0 then
    table.insert(args, 'MAXLEN')
    table.insert(args, '~')
    table.insert(args, ARGV[6])
end
table.insert(args, '*')
for i = 7, #ARGV do table.insert(args, ARGV[i]) end
table.insert(args, 'after')
table.insert(args, old[4] or '0-0')
local cursor = redis.call(unpack(args))
local previous = same and old[7] or ''
local current = encoded
if same and tonumber(timestamp) > tonumber(old[5]) then
    previous = old[6]
elseif same and tonumber(timestamp) < tonumber(old[5]) then
    -- Ingestion also ignores older out-of-order revisions.
    current = old[6]
    timestamp = old[5]
end
redis.call('HSET', KEYS[2], 'continuity', session, 'instrument', instrument,
           'environment', environment, 'cursor', cursor, 't', timestamp,
           'current', current, 'previous', previous)
return cursor
"""
