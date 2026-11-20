import os
import tempfile
import unittest
from unittest import mock

from airouter import adapters
from airouter.errors import (AllProvidersFailed, AuthError, BadRequest, QuotaExceeded,
                             TransientError, classify)
from airouter.router import Router, State, load_config


def make_router(behaviours, **settings):
    """behaviours: {provider_id: exception sınıfı ya da None (başarılı)}"""
    calls = []

    def fake(cfg, payload):
        calls.append(cfg["id"])
        exc = behaviours[cfg["id"]]
        if exc:
            raise exc("test")
        return {"text": f"cevap:{cfg['id']}"}

    adapters.ADAPTERS["fake"] = fake
    providers = [{"id": pid, "capability": "text", "type": "fake", "priority": i}
                 for i, pid in enumerate(behaviours)]
    state = State(os.path.join(tempfile.mkdtemp(), "state.json"))
    return Router(providers, settings, state=state, log=lambda m: None), calls


class RouterTests(unittest.TestCase):
    def test_limit_dolunca_siradakine_gecer_ve_bekletir(self):
        r, calls = make_router({"a": QuotaExceeded, "b": None})
        res = r.run("text", {"prompt": "x"})
        self.assertEqual(res.provider, "b")
        self.assertTrue(r.state.is_blocked("a"))
        # ikinci istekte "a" hiç denenmez
        calls.clear()
        r.run("text", {"prompt": "x"})
        self.assertEqual(calls, ["b"])

    def test_tum_hata_turlerinde_zincir_devam_eder(self):
        r, calls = make_router({"a": AuthError, "b": TransientError, "c": BadRequest,
                                "d": RuntimeError, "e": None})
        self.assertEqual(r.run("text", {"prompt": "x"}).provider, "e")
        self.assertEqual(calls, ["a", "b", "c", "d", "e"])
        self.assertFalse(r.state.is_blocked("c"))  # istek hatası bekletmez

    def test_hepsi_basarisizsa_hata(self):
        r, _ = make_router({"a": QuotaExceeded, "b": QuotaExceeded})
        with self.assertRaises(AllProvidersFailed) as ctx:
            r.run("text", {"prompt": "x"})
        self.assertEqual(len(ctx.exception.attempts), 2)

    def test_anahtari_olmayan_atlanir(self):
        r, calls = make_router({"a": None, "b": None})
        r.providers[0]["key_env"] = "OLMAYAN_ANAHTAR_XYZ"
        self.assertEqual(r.run("text", {"prompt": "x"}).provider, "b")
        self.assertEqual(calls, ["b"])

    def test_requires_rejects(self):
        r, _ = make_router({"t2v": None, "i2v": None})
        r.providers[0]["rejects"] = ["image_url"]
        r.providers[1]["requires"] = ["image_url"]
        self.assertEqual(r.run("text", {"prompt": "x"}).provider, "t2v")
        self.assertEqual(r.run("text", {"prompt": "x", "image_url": "http://a/b.png"}).provider, "i2v")

    def test_retry_after_kullanilir(self):
        r, _ = make_router({"a": None, "b": None})

        def quota(cfg, payload):
            raise QuotaExceeded("x", retry_after=5)
        adapters.ADAPTERS["quota5"] = quota
        r.providers[0]["type"] = "quota5"
        r.run("text", {"prompt": "x"})
        import time
        left = r.state.blocked_until("a") - time.time()
        self.assertTrue(0 < left <= 5)


class ClassifyTests(unittest.TestCase):
    def test_kodlar(self):
        self.assertIsInstance(classify(429), QuotaExceeded)
        self.assertIsInstance(classify(402), QuotaExceeded)
        self.assertIsInstance(classify(401), AuthError)
        self.assertIsInstance(classify(403, "forbidden"), AuthError)
        self.assertIsInstance(classify(403, "You exceeded your quota"), QuotaExceeded)
        self.assertIsInstance(classify(503), TransientError)
        self.assertIsInstance(classify(400, "insufficient credits"), QuotaExceeded)
        self.assertIsInstance(classify(422, "bad prompt"), BadRequest)


class HelperTests(unittest.TestCase):
    def test_fill(self):
        tpl = {"prompt": "{prompt}", "image_url": "{image_url}", "n": 1, "x": "a {prompt}"}
        self.assertEqual(adapters.fill(tpl, {"prompt": "kedi"}),
                         {"prompt": "kedi", "n": 1, "x": "a kedi"})

    def test_find_url(self):
        out = {"seed": 1, "video": {"url": "https://x.com/v.mp4", "content_type": "video/mp4"}}
        self.assertEqual(adapters.find_url(out), "https://x.com/v.mp4")
        self.assertEqual(adapters.find_url(["https://r.co/a.png"]), "https://r.co/a.png")

    def test_openrouter_katalog_genisletme(self):
        fake_models = [{"id": f"vendor/model-{i}:free"} for i in range(150)] + \
                      [{"id": f"vendor/paid-{i}"} for i in range(250)] + \
                      [{"id": "img/x", "architecture": {"output_modalities": ["image"]}}]
        with mock.patch.object(adapters, "openrouter_models", return_value=fake_models):
            free = adapters.expand_openrouter_catalog({"id": "or", "filter": ":free", "priority": 10})
            paid = adapters.expand_openrouter_catalog({"id": "or", "exclude": [":free"], "priority": 90})
        self.assertEqual(len(free), 150)
        self.assertEqual(len(paid), 250)
        self.assertEqual(free[0]["type"], "openai_chat")

    def test_config_yuklenir(self):
        path = os.path.join(os.path.dirname(__file__), "..", "providers.toml")
        fake_models = [{"id": f"m{i}:free"} for i in range(120)] + [{"id": f"p{i}"} for i in range(300)]
        with mock.patch.object(adapters, "openrouter_models", return_value=fake_models):
            settings, providers = load_config(path)
        caps = {p["capability"] for p in providers}
        self.assertEqual(caps, {"text", "image", "video", "tts", "music", "sfx", "stt"})
        self.assertGreater(len(providers), 400)
        for p in providers:
            self.assertIn(p["type"], adapters.ADAPTERS, p["id"])


class FalAdapterTest(unittest.TestCase):
    def test_fal_kuyruk_akisi(self):
        responses = [
            {"status_url": "https://q/s", "response_url": "https://q/r"},
            {"status": "IN_PROGRESS"},
            {"status": "COMPLETED"},
            {"video": {"url": "https://cdn/v.mp4"}},
        ]

        class R:
            def __init__(self, d): self.d, self.status_code, self.headers, self.text = d, 200, {}, ""
            def json(self): return self.d

        with mock.patch.object(adapters.requests, "request", side_effect=[R(x) for x in responses]), \
                mock.patch.dict(os.environ, {"FAL_KEY": "k"}), mock.patch.object(adapters.time, "sleep"):
            out = adapters.fal({"model": "fal-ai/x", "key_env": "FAL_KEY"}, {"prompt": "deniz"})
        self.assertEqual(out, {"url": "https://cdn/v.mp4"})


if __name__ == "__main__":
    unittest.main()
