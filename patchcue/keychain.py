"""Opt-in model credentials in the local macOS login Keychain."""

import ctypes as ct
import hashlib
import os
import sys
from contextlib import ExitStack
from functools import lru_cache
from pathlib import Path

from .core import Invalid

SERVICE = "Dawnfold reading model"
ITEM_NOT_FOUND = -25300
DUPLICATE_ITEM = -25299
INTERACTION_NOT_ALLOWED = -25308
UTF8 = 0x08000100


def _function(framework, name, result, *arguments):
    function = getattr(framework, name)
    function.restype = result
    function.argtypes = arguments
    return function


class _Keychain:
    def __init__(self):
        security = ct.CDLL("/System/Library/Frameworks/Security.framework/Security")
        core = ct.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        ptr = ct.c_void_p
        index = ct.c_long
        self._copy = _function(security, "SecItemCopyMatching", ct.c_int32, ptr, ct.POINTER(ptr))
        self._add = _function(security, "SecItemAdd", ct.c_int32, ptr, ct.POINTER(ptr))
        self._update = _function(security, "SecItemUpdate", ct.c_int32, ptr, ptr)
        self._delete = _function(security, "SecItemDelete", ct.c_int32, ptr)
        self._release = _function(core, "CFRelease", None, ptr)
        self._string = _function(core, "CFStringCreateWithCString", ptr, ptr, ct.c_char_p,
                                 ct.c_uint32)
        self._data = _function(core, "CFDataCreate", ptr, ptr, ct.c_char_p, index)
        self._data_length = _function(core, "CFDataGetLength", index, ptr)
        self._data_bytes = _function(core, "CFDataGetBytePtr", ptr, ptr)
        self._dictionary = _function(core, "CFDictionaryCreate", ptr, ptr, ct.POINTER(ptr),
                                     ct.POINTER(ptr), index, ptr, ptr)
        self._constants = {
            name: ptr.in_dll(security, name).value
            for name in (
                "kSecClass", "kSecClassGenericPassword", "kSecAttrAccount", "kSecAttrService",
                "kSecValueData", "kSecReturnData", "kSecUseAuthenticationUI",
                "kSecUseAuthenticationUIFail",
            )
        }
        self._true = ptr.in_dll(core, "kCFBooleanTrue").value

    def _own(self, stack, value):
        if not value:
            raise Invalid("Dawnfold could not prepare a Keychain request.")
        stack.callback(self._release, value)
        return value

    def _attributes(self, stack, attributes):
        keys = (ct.c_void_p * len(attributes))(*(self._constants[name] for name in attributes))
        values = (ct.c_void_p * len(attributes))(*attributes.values())
        return self._own(stack, self._dictionary(None, keys, values, len(keys), None, None))

    def _identity(self, stack, account):
        return {
            "kSecClass": self._constants["kSecClassGenericPassword"],
            "kSecAttrService": self._own(stack, self._string(None, SERVICE.encode(), UTF8)),
            "kSecAttrAccount": self._own(stack, self._string(None, account.encode(), UTF8)),
            "kSecUseAuthenticationUI": self._constants["kSecUseAuthenticationUIFail"],
        }

    def get(self, account):
        with ExitStack() as stack:
            attributes = self._identity(stack, account)
            attributes["kSecReturnData"] = self._true
            query = self._attributes(stack, attributes)
            result = ct.c_void_p()
            status = self._copy(query, ct.byref(result))
            if status in (ITEM_NOT_FOUND, INTERACTION_NOT_ALLOWED):
                return None
            if status != 0 or not result.value:
                raise Invalid("Dawnfold could not read the model key from Keychain.")
            self._own(stack, result.value)
            data = ct.string_at(self._data_bytes(result), self._data_length(result))
            try:
                return data.decode("utf-8")
            except UnicodeDecodeError as error:
                raise Invalid("The model key in Keychain could not be read.") from error

    def store(self, account, secret):
        with ExitStack() as stack:
            identity = self._identity(stack, account)
            encoded = secret.encode("utf-8")
            attributes = {"kSecValueData": self._own(stack, self._data(None, encoded, len(encoded)))}
            query = self._attributes(stack, identity)
            value = self._attributes(stack, attributes)
            status = self._update(query, value)
            if status == ITEM_NOT_FOUND:
                status = self._add(self._attributes(stack, {**identity, **attributes}), None)
                if status == DUPLICATE_ITEM:
                    status = self._update(query, value)
            if status != 0:
                raise Invalid("Dawnfold could not save the model key in Keychain.")

    def forget(self, account):
        with ExitStack() as stack:
            status = self._delete(self._attributes(stack, self._identity(stack, account)))
            if status not in (0, ITEM_NOT_FOUND):
                raise Invalid("Dawnfold could not remove the model key from Keychain.")


@lru_cache(maxsize=1)
def _backend():
    if sys.platform == "darwin":
        try:
            return _Keychain()
        except (OSError, AttributeError, ValueError):
            return None
    return None


def _account(provider, scope):
    identity = hashlib.sha256(os.fsencode(Path(scope).resolve())).hexdigest()
    return f"{provider}/{identity}"


def available():
    return _backend() is not None


def get(provider, scope):
    backend = _backend()
    return backend.get(_account(provider, scope)) if backend else None


def store(provider, scope, secret):
    backend = _backend()
    if backend is None:
        raise Invalid("Keychain model keys are unavailable on this device.")
    if not isinstance(secret, str) or not secret:
        raise Invalid("Enter a model API key first.")
    backend.store(_account(provider, scope), secret)


def forget(provider, scope):
    backend = _backend()
    if backend is not None:
        backend.forget(_account(provider, scope))
