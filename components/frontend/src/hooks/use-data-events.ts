import { useEffect } from 'react'
import { useQueryClient } from '@tanstack/react-query'

/** One app-wide stream invalidates REST caches; EventSource handles reconnection. */
export function useDataEvents(): void {
  const queryClient = useQueryClient()

  useEffect(() => {
    const source = new EventSource('/api/events')
    // Both demand queries include predictions and their derived calculations.
    const refreshDemand = () => { void queryClient.invalidateQueries({ queryKey: ['demand'] }) }
    const refreshWeather = () => { void queryClient.invalidateQueries({ queryKey: ['weather'] }) }
    const refreshAll = () => {
      void queryClient.invalidateQueries({
        predicate: ({ queryKey }) => queryKey[0] === 'demand' || queryKey[0] === 'weather',
      })
    }
    const listeners: Array<[string, () => void]> = [
      ['demand', refreshDemand],
      ['predictions', refreshDemand],
      ['weather', refreshWeather],
      ['resync', refreshAll],
      ['open', refreshAll],
    ]
    for (const [type, listener] of listeners) source.addEventListener(type, listener)

    return () => {
      for (const [type, listener] of listeners) source.removeEventListener(type, listener)
      source.close()
    }
  }, [queryClient])
}
