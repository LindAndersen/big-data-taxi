import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useDemoClock } from '../hooks/use-explorer-data'
import { resetSimulation, updateSimulation } from '../services/simulation'

const clockFormat = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/New_York',
  dateStyle: 'medium',
  timeStyle: 'medium',
})

export function SimulationControls() {
  const { data: clock, isError } = useDemoClock()
  const queries = useQueryClient()
  const update = useMutation({
    mutationFn: (command: Parameters<typeof updateSimulation>[0] | 'reset') =>
      command === 'reset' ? resetSimulation() : updateSimulation(command),
    onSuccess: async (snapshot) => {
      await queries.cancelQueries({ queryKey: ['clock'] })
      queries.setQueryData(['clock'], snapshot)
      void queries.invalidateQueries({ queryKey: ['demand'] })
      void queries.invalidateQueries({ queryKey: ['weather'] })
    },
  })

  return (
    <section aria-label="Simulation controls" className="mx-4 mb-4 space-y-3 rounded-lg border border-border p-3 text-xs">
      <h2 className="font-semibold">Simulation</h2>
      {clock && (
        <>
          <div className="space-y-1">
            <time dateTime={clock.asOf}>{clockFormat.format(new Date(clock.asOf))}</time>
            <p className="text-muted-foreground">{clock.running ? 'Running' : 'Paused'} · {clock.speed}×</p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button type="button" className="rounded border border-border px-2 py-1" disabled={update.isPending || isError}
              onClick={() => update.mutate({ running: !clock.running })}>
              {clock.running ? 'Pause' : 'Start'}
            </button>
            <form key={clock.speed} className="flex gap-1" onSubmit={(event) => {
              event.preventDefault()
              update.mutate({ speed: Number(new FormData(event.currentTarget).get('speed')) })
            }}>
              <input aria-label="Simulation speed multiplier" name="speed" type="number" min="1" max="3600"
                required defaultValue={clock.speed} className="w-16 rounded border border-border px-1" />
              <button type="submit" className="rounded border border-border px-2 py-1" disabled={update.isPending || isError}>
                Set speed
              </button>
            </form>
            <button type="button" className="rounded border border-border px-2 py-1 text-red-700"
              disabled={update.isPending || isError}
              onClick={() => {
                if (window.confirm('Clear simulated pickups, forecasts, and predictions and restart paused on January 1, 2025?')) {
                  update.mutate('reset')
                }
              }}>
              Reset simulation
            </button>
          </div>
        </>
      )}
      {!clock && !isError && <p>Loading clock…</p>}
      {isError && <p role="alert">Simulation clock is unavailable.</p>}
      {update.isError && <p role="alert">{update.error.message}</p>}
    </section>
  )
}
