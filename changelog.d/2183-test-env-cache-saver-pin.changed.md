The shard environment cache lint now pins that the `Test Environment Cache` warm-up job
installs and saves only on a cache miss, so a disabled install step cannot save a bare
interpreter under the live key (#2183).
