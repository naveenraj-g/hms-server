from app.middleware.rate_limit import RateLimitMiddleware


class SortedSetRedis:
    """The four sorted-set calls the limiter makes."""

    def __init__(self):
        self.members: dict[str, float] = {}

    async def zremrangebyscore(self, key, low, high):
        self.members = {m: s for m, s in self.members.items() if not low <= s <= high}

    async def zcard(self, key):
        return len(self.members)

    async def zadd(self, key, mapping):
        self.members.update(mapping)

    async def expire(self, key, seconds):
        pass


async def test_requests_in_the_same_second_are_all_counted():
    limiter = RateLimitMiddleware(app=None)
    redis = SortedSetRedis()
    allowed = [(await limiter._check_redis(redis, "k", 3))[0] for _ in range(5)]
    assert allowed == [True, True, True, False, False]
