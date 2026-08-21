from data_collector.sofascore.client import SofaScoreClient


client = SofaScoreClient()


event_id = 14083238

event = client.get_event(event_id)

print(
    event["event"]["homeTeam"]["name"],
    "-",
    event["event"]["awayTeam"]["name"],
)

print(
    "Score:",
    event["event"]["homeScore"]["current"],
    ":",
    event["event"]["awayScore"]["current"],
)


statistics = client.get_event_statistics(event_id)

print(
    "Statistics periods:",
    [
        item["period"]
        for item in statistics["statistics"]
    ],
)


lineups = client.get_event_lineups(event_id)

print(
    "Home players:",
    len(lineups["home"]["players"]),
)

print(
    "Away players:",
    len(lineups["away"]["players"]),
)


incidents = client.get_event_incidents(event_id)

print(
    "Incidents:",
    len(incidents["incidents"]),
)


client.close()