"""Bundled template fingerprints used as the import comparison baseline.

A workspace file still matching any template that Aikito ever shipped is
treated as unmodified. When a bundled template changes, append its new
fingerprints here and never remove old ones; a test enforces that every
current template is listed. Markdown entries include LF and CRLF variants.
"""

from __future__ import annotations

TEMPLATE_HISTORY: dict[str, frozenset[str]] = {
    "agent:agy": frozenset(
        {
            "27fcdf8eae7672f481f21542ba716f17d7578ffed28a8348e53f9f89b29a3d2c",
            "ec9a2d0c0c1139cc3d5e9229327f77134c18cc77ec876d7ee09c30e3c5c1048a",
            "0dde0f81a02e2106757b30b25fdc6ac83fd8401f5835391937105d37c4eb5dc4",
            "2336508d79dcfc01e78936381ba2e816ccb1fcaa71061ee9aca517a06bc2d654",
            "275048211117676810baa4e1b51579b2bd469ccaf035deaefe5036b6e7f59b08",
            "aece47b24648f2822cb5787be1570599e655d1a506ae393f9691a239cea8f013",
        }
    ),
    "agent:claude-code": frozenset(
        {
            "c8bc8fd22b58992d56c667cc523d9e7a41a8a5adff184afb0336b408ac44aaf8",
            "1f1a74e382c547bc5d6eb40cf8acc534465eccef262082c4d20a07f18adcf69a",
            "25eee038667d050e648efd53a4996f887d97c7fbb0ce88913d041ff13063fe39",
            "73eecae61454a3c7287b20dc5f50678a73f65d80fe138852b11f02f68225247e",
            "d63457fe0f6f946b5bf3ae63536935b3cf836399a40fd6d85081704842f4a7f5",
            "2ed3325dbb0a43bb19e5e399e73f4bf40b3db949fad80b1fc784c281140ff43f",
        }
    ),
    "agent:codex": frozenset(
        {
            "aed8b1fa17adda6adcdf7d702e1c1b97cf924ab0b67619e31196a34fb6babeb1",
            "13848ef232de0f320a4295f73cfd5ce1704ef1a0e6c9ede76466047dd3d086a9",
            "1cc5ca571a702bde460d7f3c3a377e18d0a5d2b03c47380c12ebe25b426dd342",
            "8ccb59ad2fa0f430f80fb79e3b3d182a9e8deced0acd0c4e74e5e1ac0dda5801",
            "b3ba025ee766b48d0a1b10997d58de24e4f5c4712b4fa69787fa68f298d8ae10",
            "bb4de0b4d52f13f0b0a1025c028083561cd489524551995126d422b59cc3d4b7",
            "cf3a22508f3704174aad89c852d34d25e0426b1da2efe9c31cd3375c90d8e512",
        }
    ),
    "agent:dsh": frozenset(
        {
            "c1050f9a2738b79360becf9fb0d156bca6dbce0a33c1a767aee88c099da297f1",
            "6f5dd68f62e6272d7a4ff2f3e3e3ce7e193e13eb8e934c3b01fe8ea31f9a003b",
            "18f60ad83a516cf6e77000716be182bcf6c97f1e6176ad3b652ccb6af0cbb64b",
            "da4352d6f08c5aa97e5e41215d9122e4388d8945156653a2f564a0e483d46f7f",
        }
    ),
    "agent:github-copilot": frozenset(
        {
            "aceea11e07e70b3d32adc3c1f9767673d3ebc1e1ae96116c9d60b4c613bd07ad",
            "14be82de732f553e567659d91832b6153cacb8ee1a927f4da3f4894ee3c601b7",
            "4b5edc25501b559f05f311b5a442d113c3cbebd80535c1b63ecc9e6863611114",
            "ebaa55297b4ecb5d6bed610af1f193340c528021a3aadee5d7d6057b74f88605",
            "fddba65a9756cafe34984f9b6e2c0d03b7361d1c64d789d5b6d7edf62280e2b8",
        }
    ),
    "agent:grok": frozenset(
        {
            "277aa04c7ba21e2938d0aa80ac0bf9d27a1b2630954b066fda97366b1542f40f",
            "bac2eab68f77e239497bf15b3b60dbcbfd0161355e1383f2c1a7af09544d5942",
            "60d82e16609a3700e0db069534cf6465e606dec6ef297887b0b234c6c09de035",
            "3507642b8e5648502fb315cf6f75c152b6047672daccb251b0acfd5f8cc7268b",
        }
    ),
    "agent:opencode": frozenset(
        {
            "799ec4f37c7b1c9165c1ad628a660d6ec28f4d7132db5cd0122bce232110a286",
            "3b4e0dd8b5803d383e99a8f67a38deb67346f6bd81f77751637ac2c65f0fef98",
            "1a1244ef498b633ddd0b5b120832a79affa4a5b99264f9b61e6d2073b71ae1b7",
            "3a7a6e69763080d88a30d7e334da797cb237dab1502fb8685e30621f4a7601fa",
            "56d5f99f327d609c7fefd40967850a9b649b3a457df5e7744b20111da926f868",
            "76fd84557eae2f99de7a2d0f189f49be908debd05e215ee2aa589d2516c3bf5a",
            "bd3334513a44d68de9fc27304e84303988af6d694fc29c6405aa749160f8efa4",
        }
    ),
    "agent:pi": frozenset(
        {
            "6329603a4c54e9aa2057f3306d3f80e8b597c2ae63bee94e9c654196b013268e",
            "28f6f0c69b3c63dabea02939c9a1bf87b82c9e90193bf9e6b1d860a35a7834f6",
            "0a50c4ef05ee7219d991eff4f0abb9e184875ffba5f5d1ea993caf2a4b49f812",
            "89f07ad98ed831fc86f6ff59364d696995412d9e5b927aae917009f7f4a50435",
            "04048d1ffc19fc0fae4bf67be91bba49d5a6774329aa4d228fe7766fc3e9d419",
            "fdaf25e66dd2cee4e637962334d11860dbcd5b7634a56295c0d7def0018ac422",
        }
    ),
    "config:inbox.path": frozenset(
        {
            "44cb8de0fc3427e6267340f588d93fa83a9646158158eb43e5fc253d3aa4a6b5",
            "ee91b7ac12ba8f9d0d1f03c7609317c1d238e9d2cfea17e3a10e91bdd039e6e8",
        }
    ),
    "config:memory.stale_days": frozenset(
        {
            "624b60c58c9d8bfb6ff1886c2fd605d2adeb6ea4da576068201b6c6958ce93f4",
        }
    ),
    "config:update.check": frozenset(
        {
            "b5bea41b6c623f7c09f1bf24dcae58ebab3c0cdd90ad966bc43a45b44867e12b",
        }
    ),
    "global-instructions:AGENTS.md": frozenset(
        {
            "2584f98f5e16a45f58afa5973df5c9de2549a5d5db8329b887f32723b39ed852",
            "6958678f0f1e4b05e83ef8d207d63a9de71b99a16335978937757d8375ae3da0",
            "6fe1421286cf67284623e5b0d21415411a7f45b5174f9c05ad899df4364735cf",
            "78b0f8c61bdb55f3201727fe5afcb1f9bca99cd3c32e655dddbf0d08aa093c99",
            "7a4061b4b7ec957209e148e2f67714dc5dd21cc89be873a7871fa8ea87c281ae",
            "aa50eabe919c867d147c48c7f2aa5d99b773fec3e9e45ab3c3e2ed8e8fba0121",
            "b130074fb854151d46efb813ae7271de36f52c9293100ef3a2eec9611df3571f",
            "dc604372573331181135185eb0d4cebf1caccf547113ead628cee57575b36391",
        }
    ),
    "project-field:sync_mode": frozenset(
        {
            "6efec98683cc8a510eed3cef394bc29ac75d238b37525f77035541e142b7ee45",
        }
    ),
    "project-instructions": frozenset(
        {
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        }
    ),
}


def template_fingerprints(resource_id: str) -> frozenset[str]:
    """Return the fingerprints counted as an unmodified template resource."""
    kind, _, name = resource_id.partition(":")
    if kind == "project-instructions":
        return TEMPLATE_HISTORY["project-instructions"]
    if kind == "project-field":
        return TEMPLATE_HISTORY.get(
            f"project-field:{name.partition('/')[2]}", frozenset()
        )
    return TEMPLATE_HISTORY.get(resource_id, frozenset())
