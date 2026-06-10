from nitter_scraper import NitterScraper

with NitterScraper(host="0.0.0.0", port=8008) as nitter:
    profile = nitter.get_profile("elonmusk")
    print(profile.json(indent=4))

    tweets = nitter.get_tweets("elonmusk", pages=3)
    for t in tweets:
        print(t.text)
