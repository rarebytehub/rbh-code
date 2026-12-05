
from __future__ import annotations

PALETTES: dict[str, dict[str, str]] = {
    "tokyo-night": dict(
        bg="#1A1B26", surface="#1F2335", panel="#24283B", border="#363B54",
        text="#C0CAF5", muted="#A9B1D6", dim="#8089B3",
        primary="#7AA2F7", secondary="#BB9AF7", accent="#7DCFFF",
        success="#9ECE6A", warning="#E0AF68", error="#F7768E",
    ),
    "nord": dict(
        bg="#2E3440", surface="#353C4A", panel="#3B4252", border="#4C566A",
        text="#E5E9F0", muted="#C2CADA", dim="#9AA5BA",
        primary="#88C0D0", secondary="#98B2CB", accent="#8FBCBB",
        success="#A3BE8C", warning="#EBCB8B", error="#E99BA3",
    ),
    "dracula": dict(
        bg="#282A36", surface="#2E3140", panel="#343746", border="#464A5E",
        text="#F8F8F2", muted="#C9CCE0", dim="#9BA0BF",
        primary="#BD93F9", secondary="#FF79C6", accent="#8BE9FD",
        success="#50FA7B", warning="#FFB86C", error="#FF7575",
    ),
    "gruvbox": dict(
        bg="#282828", surface="#32302F", panel="#3C3836", border="#504945",
        text="#EBDBB2", muted="#D5C4A1", dim="#A89984",
        primary="#88A99C", secondary="#D790A3", accent="#8EC07C",
        success="#B8BB26", warning="#FABD2F", error="#FB7B6C",
    ),
    "catppuccin": dict(
        bg="#1E1E2E", surface="#252537", panel="#2E2E42", border="#45475A",
        text="#CDD6F4", muted="#BAC2DE", dim="#9399B2",
        primary="#89B4FA", secondary="#CBA6F7", accent="#94E2D5",
        success="#A6E3A1", warning="#F9E2AF", error="#F38BA8",
    ),
    "rose-pine": dict(
        bg="#191724", surface="#1F1D2E", panel="#26233A", border="#403D52",
        text="#E0DEF4", muted="#C0BDDB", dim="#908CAA",
        primary="#C4A7E7", secondary="#EBBCBA", accent="#9CCFD8",
        success="#7FC4A8", warning="#F6C177", error="#EB6F92",
    ),
    "atom": dict(
        bg="#21252B", surface="#282C34", panel="#2C313A", border="#3E4451",
        text="#BAC1CA", muted="#A1A9B7", dim="#8C939F",
        primary="#61AFEF", secondary="#C87DDE", accent="#56B6C2",
        success="#98C379", warning="#E5C07B", error="#E37D85",
    ),
    "monokai": dict(
        bg="#1E1F1C", surface="#272822", panel="#2F302A", border="#49483E",
        text="#F8F8F2", muted="#CFCFC2", dim="#A0A090",
        primary="#66D9EF", secondary="#AE81FF", accent="#A6E22E",
        success="#A6E22E", warning="#E6DB74", error="#F96399",
    ),
    "solarized": dict(
        bg="#00212B", surface="#04303B", panel="#083B48", border="#1B4F5A",
        text="#BEC8C8", muted="#A7B3B3", dim="#8A9B9C",
        primary="#5CA8DD", secondary="#999CD6", accent="#4BAFA8",
        success="#97A926", warning="#C19B26", error="#E88180",
    ),
    "kanagawa": dict(
        bg="#1F1F28", surface="#2A2A37", panel="#363646", border="#54546D",
        text="#DCD7BA", muted="#C8C093", dim="#9E9A89",
        primary="#83A0DA", secondary="#AC9BC7", accent="#7FB4CA",
        success="#98BB6C", warning="#E6C384", error="#E9848F",
    ),
    "everforest": dict(
        bg="#2D353B", surface="#343F44", panel="#3D484D", border="#4F5B58",
        text="#E5DECE", muted="#CBC6B6", dim="#A1ACA4",
        primary="#89C1B9", secondary="#DBA5BF", accent="#88C396",
        success="#A7C080", warning="#DBBC7F", error="#EEA2A3",
    ),
    "night-owl": dict(
        bg="#011627", surface="#0B2236", panel="#10304A", border="#1D3B53",
        text="#D6DEEB", muted="#A7B6CC", dim="#8196B0",
        primary="#82AAFF", secondary="#C792EA", accent="#7FDBCA",
        success="#ADDB67", warning="#ECC48D", error="#F36D6A",
    ),
    "ayu": dict(
        bg="#1F2430", surface="#242B38", panel="#2D3544", border="#3E4859",
        text="#CCCAC2", muted="#B3B1AD", dim="#8E96A6",
        primary="#73D0FF", secondary="#DFBFFF", accent="#95E6CB",
        success="#D5FF80", warning="#FFCC66", error="#F28779",
    ),
    "synthwave": dict(
        bg="#241B2F", surface="#2A2139", panel="#34294F", border="#495495",
        text="#F0E6FF", muted="#D0C6EE", dim="#A398C8",
        primary="#FF7EDB", secondary="#B893FF", accent="#36F9F6",
        success="#72F1B8", warning="#FEDE5D", error="#FE606A",
    ),
    "ocean": dict(
        bg="#0F111A", surface="#141722", panel="#1A1E2C", border="#2A2F42",
        text="#C3C8E6", muted="#A6ACCD", dim="#8189AD",
        primary="#82AAFF", secondary="#C792EA", accent="#89DDFF",
        success="#C3E88D", warning="#FFCB6B", error="#F07178",
    ),
    "sakura": dict(
        bg="#1B1218", surface="#241921", panel="#2E202B", border="#4A3443",
        text="#F7E8F0", muted="#DDC4D4", dim="#B096A6",
        primary="#FF8AC2", secondary="#CDA4FF", accent="#FFB8D8",
        success="#9FE3B5", warning="#FFCB8E", error="#FF5C6C",
    ),
}
