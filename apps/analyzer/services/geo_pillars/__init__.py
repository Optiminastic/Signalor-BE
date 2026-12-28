"""The ten GEO pillars: a 0-100 score of how well a site is set up to be named by AI engines.

engine.py   the pillars, their points and the arithmetic (pure)
pages.py    which of the site's pages are read, and the facts kept from each
markup.py   page types, and whether structured data fits, is filled in and is true (pure)
keyterms.py what an AI crawler can't see without JavaScript (pure)
sitemap.py  the site's own page list and dates
offsite.py  brand mentions, knowledge panel and ratings elsewhere on the web
mentions.py the pages elsewhere that mention the brand (pure)
cited.py    the pages AI cites that leave the brand out
prompts.py  how well the pages cover the tracked prompts
bots.py     which AI bots robots.txt lets in, and what each gets when it visits
measures.py the ten measurements (pure: facts in, checks out)
runner.py   reads the site, measures, and saves one snapshot per analysis
"""
