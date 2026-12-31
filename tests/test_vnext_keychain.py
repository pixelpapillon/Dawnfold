import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from patchcue import keychain
from patchcue.core import Invalid


class KeychainTests(unittest.TestCase):
    def test_provider_and_database_path_determine_the_keychain_account(self):
        backend = Mock()
        with tempfile.TemporaryDirectory() as directory, patch.object(
            keychain, "_backend", return_value=backend,
        ):
            root = Path(directory)
            first, second = root / "a.sqlite3", root / "b.sqlite3"
            keychain.store("openai", first, "fixture-api-key")
            account = backend.store.call_args.args[0]
            keychain.get("openai", root / "." / first.name)
            backend.get.assert_called_once_with(account)
            keychain.get("openai", second)
            keychain.get("deepseek", first)
            self.assertEqual(len({call.args[0] for call in backend.get.call_args_list}), 3)
            self.assertNotIn(directory, account)
            keychain.forget("openai", first)
            backend.forget.assert_called_once_with(account)

    def test_unavailable_native_keychain_preserves_session_option(self):
        with patch.object(keychain, "_backend", return_value=None):
            self.assertFalse(keychain.available())
            self.assertIsNone(keychain.get("openai", "test.sqlite3"))
            keychain.forget("openai", "test.sqlite3")
            with self.assertRaisesRegex(Invalid, "unavailable"):
                keychain.store("openai", "test.sqlite3", "fixture-key")

    def test_duplicate_during_add_retries_update(self):
        native = object.__new__(keychain._Keychain)
        native._identity = Mock(return_value={"identity": "fixture"})
        native._attributes = Mock(side_effect=lambda _stack, attrs: attrs)
        native._own = Mock(side_effect=lambda _stack, ptr: ptr)
        native._data = Mock(return_value="fixture-data-reference")
        native._update = Mock(side_effect=[keychain.ITEM_NOT_FOUND, 0])
        native._add = Mock(return_value=keychain.DUPLICATE_ITEM)
        native.store("fixture", "fixture-key")
        native._data.assert_called_once_with(None, b"fixture-key", 11)
        self.assertEqual(native._update.call_count, 2)
        native._add.assert_called_once_with({
            "identity": "fixture", "kSecValueData": "fixture-data-reference",
        }, None)

    def test_locked_keychain_returns_no_key_instead_of_requesting_authentication(self):
        native = object.__new__(keychain._Keychain)
        native._identity = Mock(return_value={"identity": "fixture"})
        native._attributes = Mock(side_effect=lambda _stack, attrs: attrs)
        native._copy = Mock(return_value=keychain.INTERACTION_NOT_ALLOWED)
        native._true = "true-reference"
        self.assertIsNone(native.get("fixture"))
        native._copy.assert_called_once()


if __name__ == "__main__":
    unittest.main()
