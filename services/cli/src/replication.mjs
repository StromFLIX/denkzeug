// Ordered, idempotent replication. A slow or lost HTTP response never re-runs a prompt or tool.
export class TurnEvents {
  #request
  #path
  #events = []
  #seq = 0
  #sentThrough = 0
  #sending
  #sealed = false

  constructor (request, path) {
    this.#request = request
    this.#path = path
  }

  get pending () { return this.#events.length > 0 }

  append (event) {
    if (this.#sealed) return
    // Reserve the final sequence slot even if an unusually long run hits the budget.
    if (event.type !== 'finish' && this.#seq >= 4095) return
    const tail = this.#events.at(-1)
    if (event.type === 'delta' && tail?.type === 'delta' && tail.seq > this.#sentThrough && tail.text.length + event.text.length <= 8000) {
      tail.text += event.text
      return
    }
    this.#events.push({ ...event, seq: ++this.#seq })
    if (event.type === 'finish') this.#sealed = true
  }

  async flush ({ all = false, timeout = 5000 } = {}) {
    do {
      if (!this.#sending && this.pending) {
        const events = this.#events.slice(0, 16)
        this.#sentThrough = events.at(-1).seq
        this.#sending = this.#request(this.#path, { method: 'POST', body: { events }, timeout })
          .then(({ ack }) => {
            if (ack !== events.at(-1).seq) throw new Error('Denkzeug did not acknowledge the event batch.')
            this.#events.splice(0, events.length)
          }).finally(() => { this.#sending = undefined })
      }
      await this.#sending
    } while (all && this.pending)
  }
}
