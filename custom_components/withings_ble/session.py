# SPDX-License-Identifier: MIT
#
# This follows other projects. Their names and notices are at the top of protocol.py.

"""The questions of one visit, and what the device says to them.

One question is asked at a time, and only the messages in protocol.SENT are ever
sent. What the device asks for itself is not answered: that is meant for the
phone.
"""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from secrets import token_bytes
import time

from homeassistant.helpers.device_registry import format_mac

from .protocol import (
    CHALLENGE,
    ERROR,
    HELLO,
    SENT,
    Item,
    Key,
    Kind,
    Message,
    MessageReader,
    Objects,
    ProtocolError,
    allowed,
    is_proof,
    message,
    prove,
    read_battery,
    read_challenge,
    read_count,
    read_firmware,
)

# Seconds
ANSWER = 10
# Hello is said once: each time, a device makes up a new number to say something
# about, and an answer that comes late would not tell for which one it is.
GREETING = 20
GOODBYE = 2
# How long to wait before a device that is busy is asked once more
PATIENCE = 5


class DeviceError(Exception):
    """The visit ended early. The next one goes on where this one stopped."""

    # Under this name, strings.json has what to tell the owner.
    reason = "not_reached"


class UnexpectedError(DeviceError):
    """Something went wrong in here. The log says what."""

    reason = "unknown"


class NotReachedError(DeviceError):
    """The link failed or ended, or the device stopped answering."""


class NoAnswerError(NotReachedError):
    """The device did not answer in time."""


class NeedsPairingError(DeviceError):
    """The device only talks to who is paired with it."""

    reason = "needs_pairing"


class SetupModeError(DeviceError):
    """The device waits to be set up, and does not ask for a key."""

    reason = "setup_mode"


class OtherDeviceError(DeviceError):
    """This is another device than the one that is meant."""

    reason = "other_device"


class UnprovenError(OtherDeviceError):
    """The device cannot prove that it has the key."""

    reason = "wrong_key"


class KeyRefusedError(DeviceError):
    """The device has another key."""

    reason = "wrong_key"


class RefusedError(DeviceError):
    """The device does not answer a question. It may answer the next one."""

    BUSY = -2
    NOT_SIGNED_IN = (-5, -6)

    def __init__(self, code: int) -> None:
        """Keep the reason."""
        super().__init__(f"error {code}")
        self.code = code


class Session:
    """A device that is asked one thing after the other."""

    firmware: str | None = None

    def __init__(
        self,
        write: Callable[[bytes], Awaitable[None]],
        kind: Kind,
        key: Key,
        mac: str | None = None,
    ) -> None:
        """Take the way to write, the key, and the address of the device if known."""
        self._write = write
        self._kind = kind
        self._key = key
        self._mac = mac
        self._reader = MessageReader()
        # None: nothing more will come.
        self._messages: asyncio.Queue[Message | None] = asyncio.Queue()
        self._ended = ""

    def received(self, piece: bytes) -> None:
        """Take what the device sends. An error in here would be lost, so it waits."""
        try:
            for each in self._reader.feed(piece):
                self._messages.put_nowait(each)
        except ProtocolError as err:
            self.ended(str(err))

    def ended(self, reason: str = "the link ended") -> None:
        """Take note that nothing more will come."""
        self._ended = self._ended or reason
        self._messages.put_nowait(None)

    # What is asked

    async def sign_in(self) -> str:
        """Prove to have the key, and have the device prove the same.

        Return its own address. A device with another address than expected gets
        no proof. What it is asked to prove is made up only after its own
        challenge came, so it cannot have Home Assistant do that for it.
        """
        greeting = await self._ask("hello", replies=(CHALLENGE, HELLO), limit=GREETING)
        if greeting.command == HELLO:
            # It greets back, and asks for no key.
            raise SetupModeError
        try:
            address, theirs = read_challenge(greeting)
        except ProtocolError as err:
            raise NotReachedError(str(err)) from err
        mac = format_mac(address.decode())
        if self._mac not in (None, mac):
            raise OtherDeviceError("another device answered")
        ours = token_bytes(16)
        try:
            identity = await self._ask(
                "proof",
                prove(theirs, address, self._key),
                address,
                ours,
                replies=(HELLO,),
            )
        except RefusedError as err:
            if err.code in RefusedError.NOT_SIGNED_IN:
                raise KeyRefusedError(str(err)) from err
            raise
        if identity.has(Item.UNREADABLE):
            raise NotReachedError("the proof cannot be read")
        if not is_proof(identity, prove(ours, address, self._key)):
            raise UnprovenError("the device did not prove that it has the key")
        self.firmware = read_firmware(identity)
        return mac

    async def battery(self) -> int | None:
        """Return the charge in percent, if the device tells it."""
        with suppress(NoAnswerError, RefusedError):
            return read_battery(await self._ask("battery"))
        return None

    async def count(self) -> int | None:
        """Return how many readings a cuff has, if it tells that."""
        with suppress(NoAnswerError, RefusedError):
            return read_count(await self._ask("count"))
        return None

    async def read(self, name: str, found: Objects, *contents: bytes) -> None:
        """Ask for a list, and add what comes to ``found`` until the list ends.

        A device that is busy is asked once more.
        """
        # Four questions have the same command, and differ in their last number.
        _, _, number = SENT[self._kind][name].partition("0515 0004 ")
        try:
            answer = await self._ask(name, *contents)
        except RefusedError as err:
            if err.code != RefusedError.BUSY:
                raise
            await asyncio.sleep(PATIENCE)
            answer = await self._ask(name, *contents)
        while True:
            if not number or answer.get(Item.STREAM).hex() in ("", number):
                found += answer.objects
                if answer.has(Item.END):
                    return
            answer = await self._answer(answer.command, (answer.command,))

    async def say_goodbye(self) -> None:
        """End the visit. The device may be gone before it answers."""
        with suppress(DeviceError, TimeoutError):
            async with asyncio.timeout(GOODBYE):
                await self._ask("goodbye")

    # How it is asked

    async def _ask(
        self,
        name: str,
        *contents: bytes,
        replies: tuple[int, ...] = (),
        limit: float | None = None,
    ) -> Message:
        """Send a question and return the answer."""
        frame = message(self._kind, name, *contents)
        await self._send(frame)
        command = int.from_bytes(frame[1:3])
        return await self._answer(command, replies or (command,), limit)

    async def _send(self, frame: bytes) -> None:
        """Write a message. Everything that is sent passes here."""
        if not allowed(frame, self._kind, time.time()):
            raise ValueError("this message is not on the list")
        if self._ended:
            raise NotReachedError(self._ended)
        # Anything that waits here answers no question of ours.
        while not self._messages.empty():
            self._messages.get_nowait()
        try:
            async with asyncio.timeout(ANSWER):
                await self._write(frame)
        except TimeoutError:
            raise NotReachedError("the device did not take a question") from None

    async def _answer(
        self, command: int, replies: tuple[int, ...], limit: float | None = None
    ) -> Message:
        """Wait for the answer to a command. The rest is not meant for us."""
        try:
            async with asyncio.timeout(limit or ANSWER):
                while answer := await self._messages.get():
                    if answer.command in replies:
                        return answer
                    reason = answer.get(Item.ERROR)
                    if (
                        answer.command == ERROR
                        and int.from_bytes(reason[:2]) == command
                    ):
                        raise RefusedError(int.from_bytes(reason[2:6], signed=True))
        except TimeoutError:
            raise NoAnswerError("the device did not answer") from None
        raise NotReachedError(self._ended)
