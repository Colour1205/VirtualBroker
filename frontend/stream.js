// WebSocket client for live candles and quotes. It reconnects on its own and re-sends the chart subscription.
export function openStream({ onSnapshot, onCandle, onQuotes, onReset, onConnection }) {
  let socket = null, wanted = null, retry = 0, closed = false;

  function connect() {
    socket = new WebSocket(`ws://${location.host}/ws`);
    socket.onopen = () => {
      onConnection(true);
      if (wanted) socket.send(JSON.stringify(wanted));
    };
    socket.onmessage = event => {
      const message = JSON.parse(event.data);
      if (message.type === "snapshot") onSnapshot(message);
      else if (message.type === "candle") onCandle(message);
      else if (message.type === "quotes") onQuotes(message);
      else if (message.type === "reset") onReset(message);
    };
    socket.onclose = () => {
      onConnection(false);
      if (!closed) retry = setTimeout(connect, 1000);
    };
  }

  connect();
  return {
    get connected() { return socket?.readyState === WebSocket.OPEN; },
    subscribe(symbol, interval) {
      wanted = { type: "subscribe", symbol, interval };
      if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(wanted));
    },
    close() { closed = true; clearTimeout(retry); socket?.close(); },
  };
}
