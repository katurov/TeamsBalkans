from pb_mcp.redact import contains_pii, redact


def test_email_masked():
    s = redact("Пишите на ivan.petrov@gmail.com или info@startit.rs.")
    assert "@" not in s and "[email hidden]" in s


def test_phones_masked():
    for raw in ["+381 64 123 4567", "+381641234567", "064 123 4567", "011/123-4567", "00381 11 3234567", "Tel: 065 555 1234"]:
        out = redact(f"Contact {raw} now")
        assert "[phone hidden]" in out, (raw, out)
        assert not contains_pii(out), out


def test_dates_years_and_addresses_untouched():
    for s in ["2025-08-16", "2026-11-04T18:00:00+01:00", "Savska 5, 11000 Belgrade", "130M+ users", "2025–2026", "v1.40.7",
              "GITEX AI Belgrade 2027 (25-27.05.2027)", "https://youtu.be/abc123?t=120", "ISBN 978-3-16-148410-0", "Matični broj 07062729, PIB 100618836", "00334192-f9dc-55cf-8e6d-db4fc7a7fa8d"]:
        assert redact(s) == s, s


def test_thread_tail_removed():
    s = "Hey all, see you Friday.\nOn Mon, 3 Nov 2026 at 10:00 Ivan <i@x.rs> wrote:\n> old stuff +381 64 111 2222"
    out = redact(s)
    assert "wrote:" not in out and "old stuff" not in out and "Hey all" in out


def test_invites_tokens():
    out = redact("Join https://zoom.us/j/123456789?pwd=abc or t.me/+AbCdEf and https://x.rs/a?token=SECRET&x=1")
    assert "zoom.us/j" not in out and "t.me/+" not in out and "SECRET" not in out and "x=1" in out


def test_public_profiles_kept():
    s = "https://www.linkedin.com/in/katurov/ https://github.com/katurov"
    assert redact(s) == s


def test_allowlist(monkeypatch):
    monkeypatch.setenv("PB_EMAIL_ALLOWLIST", "info@startit.rs")
    assert "info@startit.rs" in redact("info@startit.rs")
