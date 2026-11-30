import unittest
from unittest.mock import MagicMock, patch


class TestEmbedBatch(unittest.TestCase):
    def test_embed_batch_returns_one_vector_per_input(self):
        from services.embeddings import embed_batch

        fake_client = MagicMock()
        fake_client.embed.return_value.embeddings = [[0.1] * 1024, [0.2] * 1024]

        with patch("services.embeddings.get_voyage_client", return_value=fake_client):
            result = embed_batch(["hello", "world"])

        self.assertEqual(len(result), 2)
        self.assertEqual(len(result[0]), 1024)
        fake_client.embed.assert_called_once()
        call_args = fake_client.embed.call_args
        self.assertEqual(call_args.args[0], ["hello", "world"])

    def test_embed_batch_splits_over_128(self):
        from services.embeddings import embed_batch

        fake_client = MagicMock()

        def _embed(texts, **kw):
            resp = MagicMock()
            resp.embeddings = [[0.0] * 1024 for _ in texts]
            return resp

        fake_client.embed.side_effect = _embed

        with patch("services.embeddings.get_voyage_client", return_value=fake_client):
            result = embed_batch([f"chunk {i}" for i in range(200)])

        self.assertEqual(len(result), 200)
        # Two calls: 128 + 72
        self.assertEqual(fake_client.embed.call_count, 2)

    def test_embed_batch_empty_returns_empty(self):
        from services.embeddings import embed_batch

        result = embed_batch([])
        self.assertEqual(result, [])


class TestCodeTokenBudget(unittest.TestCase):
    def test_token_budget_split_preserves_all_vectors_in_order(self):
        from types import SimpleNamespace

        from voyageai.error import InvalidRequestError

        from services.embeddings import embed_code_batch

        client = MagicMock()

        def embed(batch, **kwargs):
            self.assertEqual(
                kwargs, dict(model="voyage-code-3", input_type="document", output_dimension=1024)
            )
            if len(batch) > 32:
                raise InvalidRequestError(
                    "The max allowed tokens per submitted batch is 120000. "
                    "Your batch has 125262 tokens after truncation. "
                    "Please lower the number of tokens in the batch."
                )
            return SimpleNamespace(embeddings=[[int(text)] for text in batch])

        client.embed.side_effect = embed
        with patch("services.embeddings.get_voyage_client", return_value=client):
            result = embed_code_batch([str(i) for i in range(131)])
        self.assertEqual(result, [[i] for i in range(131)])
        self.assertEqual(client.embed.call_count, 8)

    def test_other_invalid_requests_are_not_retried(self):
        from voyageai.error import InvalidRequestError

        from services.embeddings import embed_code_batch

        client = MagicMock()
        error = InvalidRequestError("Invalid model or output dimension")
        client.embed.side_effect = error
        with patch("services.embeddings.get_voyage_client", return_value=client):
            with self.assertRaises(InvalidRequestError) as caught:
                embed_code_batch(["one", "two"])
        self.assertIs(caught.exception, error)
        client.embed.assert_called_once()

    def test_single_input_rejection_terminates(self):
        from voyageai.error import InvalidRequestError

        from services.embeddings import embed_code_batch

        client = MagicMock()
        client.embed.side_effect = InvalidRequestError(
            "The max allowed tokens per submitted batch is 120000. "
            "Please lower the number of tokens in the batch."
        )
        with patch("services.embeddings.get_voyage_client", return_value=client):
            with self.assertRaises(InvalidRequestError):
                embed_code_batch(["one"])
        client.embed.assert_called_once()

    def test_small_batch_remains_one_request_and_empty_needs_no_client(self):
        from services.embeddings import embed_code_batch

        client = MagicMock()
        client.embed.return_value.embeddings = [[1.0], [2.0]]
        with patch("services.embeddings.get_voyage_client", return_value=client):
            self.assertEqual(embed_code_batch(["one", "two"]), [[1.0], [2.0]])
            self.assertEqual(embed_code_batch([]), [])
        client.embed.assert_called_once()
