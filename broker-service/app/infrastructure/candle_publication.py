"""Append a revision and advance its source-bound two-bar snapshot atomically."""

PUBLISH_CANDLE = """
local session, instrument, environment, encoded, maxlen = unpack(ARGV)
local candle = cjson.decode(encoded)
local timestamp = candle.t
local old = redis.call('HMGET', KEYS[2], 'continuity', 'instrument', 'environment',
                       'boundary', 't', 'current', 'previous')
local same = old[1] == session and old[2] == instrument and old[3] == environment
             and redis.call('EXISTS', KEYS[1]) == 1
local args = {'XADD', KEYS[1]}
if tonumber(maxlen) > 0 then
    table.insert(args, 'MAXLEN')
    table.insert(args, '~')
    table.insert(args, maxlen)
end
local boundary = old[4]
if not same or not boundary then
    boundary = redis.call('XADD', KEYS[1], '*', 'event', 'interrupted')
end
table.insert(args, '*')
for _, field in ipairs({'o','h','l','c','v','t'}) do
    table.insert(args, field)
    table.insert(args, candle[field])
end
local cursor = redis.call(unpack(args))
local previous = same and old[7] or ''
local current = encoded
if same and tonumber(timestamp) > tonumber(old[5]) then
    previous = old[6]
elseif same and tonumber(timestamp) < tonumber(old[5]) then
    if previous == '' or tonumber(cjson.decode(previous).t) <= tonumber(timestamp) then
        previous = encoded
    end
    current = old[6]
    timestamp = old[5]
end
redis.call('HSET', KEYS[2], 'continuity', session, 'instrument', instrument,
           'environment', environment, 'cursor', cursor, 't', timestamp,
           'current', current, 'previous', previous, 'boundary', boundary)
return cursor
"""
