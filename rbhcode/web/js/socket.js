
export class Socket extends EventTarget {
  constructor() {
    super();
    this.ws = null; this.retry = 0; this.closed = false; this.online = false;
  }

  connect() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws`);
    this.ws = ws;
    ws.onopen = () => {
      this.retry = 0; this.online = true;
      this.dispatchEvent(new CustomEvent("status", { detail: "open" }));
      this._ping = setInterval(() => this.send({ type: "ping" }), 25000);
    };
    ws.onmessage = (m) => {
      let batch;
      try { batch = JSON.parse(m.data); } catch { return; }
      for (const ev of batch) this.dispatchEvent(new CustomEvent("event", { detail: ev }));
    };
    ws.onclose = (e) => {
      clearInterval(this._ping);
      this.online = false;
      const refused = e.code === 1008;
      this.dispatchEvent(new CustomEvent("status", { detail: refused ? "refused" : "closed" }));
      if (this.closed || refused) return;
      const wait = Math.min(8000, 400 * 2 ** this.retry++);
      setTimeout(() => this.connect(), wait);
    };
    ws.onerror = () => ws.close();
  }

  send(obj) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) { this.ws.send(JSON.stringify(obj)); return true; }
    return false;
  }
}
