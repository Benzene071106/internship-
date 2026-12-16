"""Send the fairness workload to the demo gateway at a gentler pace."""

import asyncio

import aiohttp

from scripts.fairness import workload


GATEWAY = "http://demo:8001"
ARRIVAL_SCALE = 10


async def replay(client, gateway, arrivals):
    async def send(arrival):
        await asyncio.sleep(arrival.arrival_t * ARRIVAL_SCALE)
        request = arrival.req
        async with client.post(
            f"{gateway}/v1/completions",
            headers={"X-Group": request.tenant},
            json={"model": "demo-vllm", "prompt": "fixture", "max_tokens": request.max_tokens},
        ) as response:
            await response.read()
            return response.status == 200

    results = await asyncio.gather(*(send(arrival) for arrival in arrivals), return_exceptions=True)
    return sum(result is True for result in results)


async def main():
    arrivals = workload()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as client:
        while True:
            completed = await replay(client, GATEWAY, arrivals)
            print(f"Demo gateway completions: {completed}/{len(arrivals)}")
            await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(main())
