"""Start dictation only after a solitary physical hold; never synthesize input."""
import threading


class HoldGate:
    def __init__(self, delay=.3, timer_factory=threading.Timer, can_start=lambda: True,
                 on_activate=lambda name: None, on_cancel=lambda name: None, on_release=lambda name: None,
                 is_down=lambda name: None):
        self.on_activate = on_activate
        self.on_cancel = on_cancel
        self.on_release = on_release
        self.can_start = can_start
        # is_down(name) -> True / False from the system key state, None when unknown.
        self.is_down = is_down
        self.delay = delay
        self.timer_factory = timer_factory
        self.lock = threading.RLock()
        self.down = set()
        self.pending = {}

    def _invalidate(self, entry):
        entry['combined'] = True
        entry['timer'].cancel()
        if entry['started'] and entry['task'].is_recording:
            entry['task'].cancel()
        self.on_cancel(entry['name'])

    def _drop_stale(self, name):
        # Win+L, UAC and Ctrl+Alt+Del switch to the secure desktop before the keys
        # are released, so their key-up never reaches the hook. Left in place, such
        # a key would make every later hold look like a chord and block dictation.
        for other in list(self.down):
            if other == name or other in self.pending:
                continue
            try:
                released = self.is_down(other) is False
            except Exception:
                released = False
            if released:
                self.down.discard(other)

    def key_down(self, name, task=None):
        with self.lock:
            if name in self.down:
                return
            self._drop_stale(name)
            self.down.add(name)
            for other, entry in self.pending.items():
                if other != name:
                    self._invalidate(entry)
            if task is None:
                return
            entry = dict(name=name, task=task, started=False, combined=len(self.down)!=1)
            def activate():
                with self.lock:
                    if (self.pending.get(name) is entry and not entry['combined']
                            and self.down == {name} and self.can_start()):
                        self.on_activate(name)
                        try:
                            task.launch()
                        except Exception:
                            self.on_cancel(name)
                            raise
                        entry['started'] = True
            timer = self.timer_factory(self.delay, activate)
            timer.daemon = True
            entry['timer'] = timer
            self.pending[name] = entry
            if not entry['combined']:
                timer.start()

    def key_up(self, name):
        with self.lock:
            self.down.discard(name)
            entry = self.pending.pop(name, None)
            if entry:
                entry['timer'].cancel()
                if entry['started'] and entry['task'].is_recording:
                    entry['task'].finish()
                self.on_release(name)
            return entry

    def interrupt(self):
        with self.lock:
            for entry in self.pending.values():
                self._invalidate(entry)

    def reset(self):
        """Forget every key after the session was locked or a secure prompt closed.

        Releases that happened on the secure desktop were never seen, so whatever
        is still recorded here is stale. Unlike interrupt(), nothing is re-pressed:
        the physical keys are already up.
        """
        with self.lock:
            for entry in self.pending.values():
                entry['combined'] = True
                entry['timer'].cancel()
                if entry['started'] and entry['task'].is_recording:
                    entry['task'].cancel()
                self.on_release(entry['name'])
            self.pending.clear()
            self.down.clear()

    def close(self):
        with self.lock:
            self.interrupt()
            self.pending.clear()
            self.down.clear()
