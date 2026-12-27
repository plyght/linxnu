import contextlib
import subprocess
import threading
import time

from session import client_env


class Playback:
    def __init__(self, command, *, offline=False, output=subprocess.DEVNULL):
        self.command = tuple(command)
        self.options = ("--offline",) if offline else ()
        self.output = output
        self.lock = threading.Lock()
        self.players = []
        self.failures = 0

    def accept(self, peer):
        with self.lock:
            if self.players is None:
                return
            for player in self.players.copy():
                if player.poll() is not None:
                    self.failures += int(player.returncode != 0)
                    self.players.remove(player)
            if len(self.players) >= 4:
                return
            fd = peer.fileno()
            try:
                player = subprocess.Popen([*self.command, str(fd), *self.options], pass_fds=(fd,),
                                          env=client_env(), stdin=subprocess.DEVNULL, stdout=self.output,
                                          stderr=subprocess.DEVNULL)
            except OSError:
                self.failures += 1
                return
            self.players.append(player)

    def close(self):
        with self.lock:
            players, self.players = self.players, None
        deadline = time.monotonic() + 2
        for player in players or ():
            with contextlib.suppress(subprocess.TimeoutExpired):
                player.wait(timeout=max(0, deadline - time.monotonic()))
            if player.poll() is None:
                player.kill()
                player.wait()
            self.failures += int(player.returncode != 0)
