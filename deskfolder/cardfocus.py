"""Ephemeral focus effects. Never persist faded opacity or move desktop cards."""
import os

from PyQt6.QtCore import QObject, QRect
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
import desklayout as layout


def channel(kind, pid):
    return f'DeskFolder-focus-{kind}-{pid}'


class FocusReceiver(QObject):
    """Each side widget restores itself when the popup connection ends."""
    def __init__(self, widget, kind):
        super().__init__(widget)
        self.widget = widget
        self.connections = {}
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.server.newConnection.connect(self.accept)
        self.server.listen(channel(kind, os.getpid()))

    def accept(self):
        while self.server.hasPendingConnections():
            client = self.server.nextPendingConnection()
            if not self.connections:
                self.original = self.widget.windowOpacity()
            self.connections[client] = 255
            client.readyRead.connect(self.read)
            client.disconnected.connect(self.release)
            self.consume(client)

    def read(self):
        self.consume(self.sender())

    def consume(self, client):
        data = bytes(client.readAll())
        if data and client in self.connections:
            self.connections[client] = data[-1]
            self.apply()

    def apply(self):
        self.widget.setWindowOpacity(self.original*min(self.connections.values(),default=255)/255)

    def release(self):
        client = self.sender()
        self.connections.pop(client, None)
        self.apply()
        client.deleteLater()


class CardFocus:
    def __init__(self, popup, directory):
        owner = popup.owner
        panel = popup.panel
        cards = [w for w in owner.app.wins if w is not owner]
        memo = getattr(owner.app,'memo',None)
        if memo is not None:
            cards.append(memo)
        self.local = [(w,w.windowOpacity()) for w in cards
                      if w.isVisible() and panel.intersects(w.geometry())]
        self.remotes = []
        self.level = None
        box = layout.widget_box(directory,'music')
        if box and panel.intersects(QRect(*box)):
            pid = layout.widget_data(directory,'music').get('pid')
            client = QLocalSocket(popup)
            client.connected.connect(self.sync_remotes)
            self.remotes.append(client)
            client.connectToServer(channel('music',pid))

    def frame(self, t):
        # Clear neighbours early, bring them back only as the panel retreats.
        u = min(1.,t/.48)
        level = round(255*(1-u*u*(3-2*u)))
        if level == self.level:
            return
        self.level = level
        for widget, opacity in self.local:
            widget.setWindowOpacity(opacity*level/255)
        self.sync_remotes()

    def sync_remotes(self):
        if self.level is None:
            return
        for client in self.remotes:
            if client.state() == QLocalSocket.LocalSocketState.ConnectedState:
                client.write(bytes([self.level]))

    def restore(self):
        self.frame(0.)
        for client in self.remotes:
            client.disconnectFromServer()
        self.local.clear()
        self.remotes.clear()
