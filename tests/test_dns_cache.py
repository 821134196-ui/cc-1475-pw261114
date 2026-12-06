"""缓存 TTL / 否定缓存语义测试。"""

import unittest

from dns_lab.dns_cache import Cache, RR


class CacheTests(unittest.TestCase):
    def test_positive_entry_fresh_then_expired(self):
        cache = Cache()
        rr = RR("www.lab.test", "A", "10.77.1.101", 30)
        cache.put_positive(("www.lab.test", "A"), [rr], 30, now=100.0)
        self.assertIsNotNone(cache.get(("www.lab.test", "A"), 129.9))
        # expires_at = 130；到 130 即过期（边界按 >= 处理）
        self.assertIsNone(cache.get(("www.lab.test", "A"), 130.0))
        self.assertEqual(len(cache), 0)  # 惰性删除

    def test_explicit_fetched_at_keeps_old_ttl_generation(self):
        # 在 t=0 以旧 TTL 600 写入、fetched_at=-100 的条目，
        # 其寿命不被 t=0 的 TTL 调低追溯改变（过期时刻 = -100+600 = 500）。
        cache = Cache()
        cache.put_positive(("lab.test", "NS"),
                           [RR("lab.test", "NS", "ns-old-a.lab.test", 600)],
                           600, now=0.0, fetched_at=-100.0)
        entry = cache.get(("lab.test", "NS"), 499.0)
        self.assertIsNotNone(entry)
        self.assertIsNone(cache.get(("lab.test", "NS"), 500.0))

    def test_negative_entry_ttl(self):
        cache = Cache()
        cache.put_negative(("www.lab.test", "A"), neg_ttl=120, now=720.0)
        neg = cache.get(("www.lab.test", "A"), 800.0)
        self.assertIsNotNone(neg)
        self.assertFalse(neg.positive)
        self.assertEqual(cache.alive_negative_count(800.0), 1)
        self.assertIsNone(cache.get(("www.lab.test", "A"), 840.0))
        self.assertEqual(cache.alive_negative_count(840.0), 0)


if __name__ == "__main__":
    unittest.main()
