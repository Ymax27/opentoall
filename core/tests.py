import re
from datetime import timedelta
from html import unescape
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone, translation

from core.models import Contribution, Issue, Profile
from core.services.metrics import (
    compute_beginner_friendly_score,
    detect_foundation,
    estimate_difficulty,
)


# --------------------------------------------------------------------------- #
# Metrics (pure functions, no DB)                                             #
# --------------------------------------------------------------------------- #
def test_beginner_friendly_score_bounds():
    repo = {"has_wiki": True, "open_issues_count": 5}
    community = {"files": {"contributing": {}, "code_of_conduct": {}}}
    score = compute_beginner_friendly_score(repo, community, merged_first_pr_ratio=0.8)
    assert 0.0 <= score <= 1.0


def test_estimate_difficulty():
    assert estimate_difficulty(["good first issue"]) == "beginner"
    assert estimate_difficulty(["expert", "complex"]) == "advanced"
    assert estimate_difficulty(["refactor"]) == "intermediate"


def test_detect_foundation():
    assert detect_foundation("kubernetes/kubernetes") == "CNCF"
    assert detect_foundation("apache/airflow") == "Apache"
    assert detect_foundation("some/random") == ""


# --------------------------------------------------------------------------- #
# Models                                                                      #
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
@pytest.mark.parametrize(
    "size_kb, category, bars",
    [
        (1, "léger", 1),
        (49_999, "léger", 1),
        (50_000, "moyen", 2),
        (499_999, "moyen", 2),
        (500_000, "lourd", 3),
    ],
)
def test_issue_size_category_and_bars(size_kb, category, bars):
    issue = Issue.objects.create(
        github_issue_id=size_kb, title="Test", url="https://github.com",
        repo_full_name="test/test", repo_size_kb=size_kb,
    )
    assert issue.size_category() == category
    assert issue.size_bars == bars
    assert issue.repo_owner == "test"
    assert issue.repo_name == "test"


@pytest.mark.django_db
def test_issue_percentage_properties():
    issue = Issue.objects.create(
        github_issue_id=2, title="T", url="https://x", repo_full_name="a/b",
        beginner_friendly_score=0.85, pr_acceptance_rate=0.9,
    )
    assert issue.beginner_friendly_pct == 85
    assert issue.pr_acceptance_pct == 90


@pytest.mark.django_db
def test_profile_created_for_new_user_and_counts():
    user = User.objects.create_user("dev1")
    # Signal creates the profile automatically.
    assert Profile.objects.filter(user=user).exists()
    Contribution.objects.create(
        user=user, repo_full_name="a/b", pr_url="https://x", merged_at=None,
    )
    assert user.profile.total_prs == 1
    assert user.profile.merged_prs == 0


# --------------------------------------------------------------------------- #
# Views                                                                       #
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
def test_home_page_loads(client):
    assert client.get(reverse("home")).status_code == 200


@pytest.mark.django_db
def test_home_page_includes_faq(client):
    resp = client.get(reverse("home"))
    assert resp.status_code == 200
    html = resp.content.decode()
    assert 'id="faq"' in html
    assert "Questions fréquentes" in html
    assert "Pour qui est OpenToAll" in html
    assert "poids du clone" in html.lower() or "Poids du clone" in html or "poids du clone" in html
    assert "Est-ce gratuit" in html
    assert "classement" in html.lower()
    assert len(resp.context["faq_items"]) >= 5


@pytest.mark.django_db
def test_home_page_why_opentoall_section(client):
    resp = client.get(reverse("home"))
    assert resp.status_code == 200
    html = resp.content.decode()
    assert 'id="why"' in html
    assert "Pourquoi OpenToAll" in html
    assert "poids du clone" in html.lower()
    assert "mainteneurs" in html.lower()
    assert len(resp.context["why_items"]) >= 3
    assert b"#why" in resp.content


@pytest.mark.django_db
def test_home_page_brands_clone_weight(client):
    """#52 — Poids du clone named + buckets explained on the homepage."""
    resp = client.get(reverse("home"))
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "Poids du clone" in html
    assert "léger" in html.lower()
    assert "50" in html and "Mo" in html
    assert "500" in html
    assert "lourd" in html.lower()
    assert 'class="weight-meter"' in html


@pytest.mark.django_db
def test_home_page_testimonials_section_ready(client):
    """#53 — social-proof block live and ready for real quotes."""
    resp = client.get(reverse("home"))
    assert resp.status_code == 200
    html = resp.content.decode()
    assert 'id="voices"' in html
    assert "Ils ont commencé ici" in html
    assert "show-and-tell" in html
    assert 'href="#voices"' in html or "#voices" in html
    assert list(resp.context["testimonials"]) == []
    assert "prêts" in html.lower() or "prête" in html.lower()


@pytest.mark.django_db
def test_home_page_renders_testimonial_quotes(client, monkeypatch):
    """#53 — real quotes from TESTIMONIAL_ITEMS appear with handle + outcome."""
    from core import views as core_views

    sample = (
        {
            "name": "Amina",
            "github": "amina-dev",
            "quote": "Repo léger, issue claire, première PR mergée.",
            "outcome": "Première PR mergée · connexion limitée",
        },
    )
    monkeypatch.setattr(core_views, "TESTIMONIAL_ITEMS", sample)
    resp = client.get(reverse("home"))
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "Amina" in html
    assert "@amina-dev" in html
    assert "Repo léger, issue claire" in html
    assert "Première PR mergée" in html
    assert "https://github.com/amina-dev" in html
    assert "La section est prête" not in html


@pytest.mark.django_db
def test_explore_page_and_htmx(client):
    Issue.objects.create(
        github_issue_id=3, title="Fix bug", url="https://x",
        repo_full_name="org/repo", language="Python", difficulty="beginner",
    )
    full = client.get(reverse("explore"))
    assert full.status_code == 200
    assert b"Fix bug" in full.content
    assert b'id="list-loader"' in full.content
    # The live region exists and starts empty so HTMX events can fill it
    # (aria-live only announces content changes).
    assert b'<span id="list-status" class="sr-only" role="status" aria-live="polite"></span>' in full.content
    assert b"htmx:beforeRequest" in full.content

    partial = client.get(reverse("explore"), HTTP_HX_REQUEST="true")
    assert partial.status_code == 200
    # HTMX response is the fragment, not the full page (no <html>).
    assert b"<html" not in partial.content


@pytest.mark.django_db
def test_explore_language_filter(client):
    Issue.objects.create(github_issue_id=4, title="Py", url="https://x",
                         repo_full_name="a/py", language="Python")
    Issue.objects.create(github_issue_id=5, title="Go", url="https://x",
                         repo_full_name="a/go", language="Go")
    resp = client.get(reverse("explore"), {"language": "Go"})
    assert b"Go" in resp.content
    assert b">Py<" not in resp.content


@pytest.mark.django_db
def test_leaderboard_and_profile(client):
    user = User.objects.create_user("kwame")
    profile = user.profile
    profile.github_username = "kwame"
    profile.country = "Ghana"
    profile.save()
    Contribution.objects.create(user=user, repo_full_name="a/b", pr_url="https://x")

    assert client.get(reverse("leaderboard")).status_code == 200
    assert client.get(reverse("profile", args=["kwame"])).status_code == 200


@pytest.mark.django_db
@pytest.mark.parametrize("view_name", ["explore", "leaderboard"])
def test_cached_pages_navbar_matches_auth_state(client, view_name):
    """Explore/Leaderboard must not serve a cached navbar from another visitor (#38)."""
    cache.clear()
    Issue.objects.create(
        github_issue_id=38,
        title="Cache auth issue",
        url="https://github.com/a/b/issues/38",
        repo_full_name="a/b",
        language="Python",
    )
    ranked = User.objects.create_user("ranked")
    ranked.profile.github_username = "ranked"
    ranked.profile.save()
    Contribution.objects.create(
        user=ranked, repo_full_name="a/b", pr_url="https://example.com/pr/38"
    )

    login_url = reverse("account_login").encode()
    logout_url = reverse("account_logout").encode()
    url = reverse(view_name)

    anon_first = client.get(url)
    assert anon_first.status_code == 200
    assert login_url in anon_first.content
    assert logout_url not in anon_first.content

    user = User.objects.create_user("navuser")
    user.profile.github_username = "navuser"
    user.profile.save()
    client.force_login(user)

    auth = client.get(url)
    assert auth.status_code == 200
    assert login_url not in auth.content
    assert logout_url in auth.content
    assert b"navuser" in auth.content

    cache.clear()
    client.force_login(user)
    assert client.get(url).status_code == 200
    client.logout()

    anon_after = client.get(url)
    assert anon_after.status_code == 200
    assert login_url in anon_after.content
    assert logout_url not in anon_after.content
    assert b"navuser" not in anon_after.content


def test_health_does_not_touch_the_database(client):
    assert client.get(reverse("health")).status_code == 200
    assert client.head(reverse("health")).status_code == 200


@pytest.mark.django_db
def test_health_is_fast_enough_for_cron(client, django_assert_num_queries):
    """The health endpoint must complete in milliseconds for cron-job.org.

    cron-job.org disables jobs that time out repeatedly (~30s limit).
    This endpoint powers both the keep-alive cron (every 10 min) and
    Kubernetes liveness probes, so it must never touch the database.
    """
    with django_assert_num_queries(0):
        response = client.get(reverse("health"))
    assert response.status_code == 200
    assert response.content == b"ok"


@pytest.mark.django_db
def test_fetch_issues_trigger_requires_token(client, settings):
    settings.FETCH_ISSUES_TOKEN = "secret-token"
    assert client.get(reverse("fetch_issues_trigger")).status_code == 403
    assert client.get(
        reverse("fetch_issues_trigger"), {"token": "wrong"}
    ).status_code == 403


@pytest.mark.django_db
def test_fetch_issues_trigger_starts_async(client, settings, monkeypatch):
    settings.FETCH_ISSUES_TOKEN = "secret-token"
    called = {}

    def fake_ingest(**kwargs):
        called["pages"] = kwargs.get("pages")
        return 0

    monkeypatch.setattr("core.tasks.ingest_issues", fake_ingest)
    # Force sync path so the test does not rely on threads.
    resp = client.get(
        reverse("fetch_issues_trigger"),
        {"token": "secret-token", "sync": "1", "pages": "1"},
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert called.get("pages") == 1


@pytest.mark.django_db
def test_explore_filters_have_accessible_labels(client):
    resp = client.get(reverse("explore"))
    content = resp.content.decode()
    for field_id in ("search-filter", "sort-filter", "language-filter", "clone-size-filter"):
        assert f'for="{field_id}"' in content
        assert f'id="{field_id}"' in content


@pytest.mark.django_db
def test_explore_explains_clone_weight_filter(client):
    """#52 — Explore filter help names Poids du clone and the size buckets."""
    resp = client.get(reverse("explore"))
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "Poids du clone" in html
    assert 'id="clone-size-help"' in html
    assert 'aria-describedby="clone-size-help"' in html
    assert "Léger" in html and "50 Mo" in html
    assert "500 Mo" in html
    assert "moyen" in html.lower()
    assert "lourd" in html.lower()


@pytest.mark.parametrize("has_updated_at", [True, False])
def test_issue_card_updated_date(has_updated_at):
    updated_at = timezone.now() - timedelta(days=3, minutes=1) if has_updated_at else None
    issue = Issue(
        pk=1, github_issue_id=1, title="Test issue", url="https://github.com/a/b/issues/1",
        repo_full_name="a/b", issue_updated_at=updated_at,
    )
    with translation.override("fr"):
        html = render_to_string("core/_issue_card.html", {"issue": issue})

    if has_updated_at:
        assert f'<time datetime="{updated_at.isoformat()}">' in html
        assert "Mise à jour" in html
        assert "il y a 3 jours" in html.replace("\xa0", " ")
    else:
        assert "<time" not in html
        assert "Mise à jour" not in html
        assert "None" not in html


@pytest.mark.django_db
@pytest.mark.parametrize("htmx", [False, True])
@pytest.mark.parametrize(
    "max_size, expected_sizes",
    [
        ("", [49_999, 50_000, 499_999, 500_000]),
        ("50000", [49_999]),
        ("500000", [49_999, 50_000, 499_999]),
    ],
)
def test_explore_clone_size_filter(client, max_size, expected_sizes, htmx):
    cache.clear()
    for size in [49_999, 50_000, 499_999, 500_000]:
        Issue.objects.create(
            github_issue_id=size, title=f"Repo {size}", url="https://github.com/a/b",
            repo_full_name="a/b", repo_size_kb=size, stars_count=size,
        )

    response = client.get(
        reverse("explore"), {"max_size": max_size},
        HTTP_HX_REQUEST="true" if htmx else "false",
    )
    assert response.status_code == 200
    assert response.context["total_count"] == len(expected_sizes)
    assert sorted(issue.repo_size_kb for issue in response.context["page_obj"]) == expected_sizes
    html = response.content.decode()
    for size in [49_999, 50_000, 499_999, 500_000]:
        assert (f">Repo {size}</h3>" in html) == (size in expected_sizes)
    if htmx:
        assert "<html" not in html
    else:
        assert f'<option value="{max_size}" selected>' in html


@pytest.mark.django_db
@pytest.mark.parametrize("htmx", [False, True])
@pytest.mark.parametrize("max_size", [50_000, 500_000])
def test_explore_clone_size_filter_pagination(client, max_size, htmx):
    cache.clear()
    Issue.objects.bulk_create([
        Issue(
            github_issue_id=i + 1, title=f"Matching {i}", url="https://github.com/a/b",
            repo_full_name="a/b", repo_size_kb=max_size - 1, stars_count=i,
            language="Python",
        )
        for i in range(31)
    ])
    Issue.objects.create(
        github_issue_id=100, title="Excluded boundary", url="https://github.com/a/b",
        repo_full_name="a/b", repo_size_kb=max_size, stars_count=100, language="Python",
    )
    params = {"max_size": str(max_size), "language": "Python", "sort": "stars"}
    headers = {"HTTP_HX_REQUEST": "true" if htmx else "false"}
    response = client.get(reverse("explore"), params, **headers)
    assert response.context["total_count"] == 31
    links = re.findall(r'(?:href|hx-get)="([^"]+)"', response.content.decode())
    page_links = [link for link in links if "page=" in link]
    assert page_links
    for link in page_links:
        query = parse_qs(urlsplit(unescape(link)).query)
        assert query["max_size"] == [str(max_size)]
        assert query["language"] == ["Python"]
        assert query["sort"] == ["stars"]

    next_page = next(link for link in page_links if "page=2" in link)
    response = client.get(reverse("explore") + "?" + urlsplit(unescape(next_page)).query, **headers)
    assert response.status_code == 200
    assert response.context["page_obj"].number == 2
    assert len(response.context["page_obj"]) == 1
    assert b"Excluded boundary" not in response.content


@pytest.mark.django_db
def test_leaderboard_pagination(client, monkeypatch):
    cache.clear()
    # Small page size so we don't need 50+ users. The view reads this module
    # constant at request time, so patching it works.
    monkeypatch.setattr("core.views.LEADERBOARD_PAGE_SIZE", 2)

    # lbuser{i} has i contributions. Odd i -> Ghana (1, 3, 5), even -> Nigeria (2, 4).
    for i in range(1, 6):
        user = User.objects.create_user(f"lbuser{i}")
        profile = user.profile  # created by signal
        profile.github_username = f"lbuser{i}"
        profile.country = "Ghana" if i % 2 else "Nigeria"
        profile.save()
        Contribution.objects.bulk_create([
            Contribution(
                user=user, repo_full_name="a/b", title=f"pr{j}",
                pr_url=f"https://example.com/{i}/{j}",
            )
            for j in range(i)
        ])

    url = reverse("leaderboard")

    # Page 1: hero is #1; list still includes #2 (not dropped after a podium slice).
    r1 = client.get(url)
    assert r1.status_code == 200
    assert r1.context["page_obj"].number == 1
    assert [p.github_username for p in r1.context["profiles"]] == ["lbuser5", "lbuser4"]
    assert r1.context["top"].github_username == "lbuser5"
    assert [p.github_username for p in r1.context["rest"]] == ["lbuser4"]
    assert r1.context["rest_offset"] == 1
    assert b">02<" in r1.content
    assert b"lbuser4" in r1.content

    # Page 2: no hero, ranks continue from 3.
    r2 = client.get(url, {"page": 2})
    assert r2.status_code == 200
    assert r2.context["top"] is None
    assert r2.context["page_obj"].start_index() == 3
    assert [p.github_username for p in r2.context["profiles"]] == ["lbuser3", "lbuser2"]
    assert [p.github_username for p in r2.context["rest"]] == ["lbuser3", "lbuser2"]
    assert r2.context["rest_offset"] == 2

    # Bad or out-of-range page numbers must not crash.
    assert client.get(url, {"page": "abc"}).status_code == 200
    assert client.get(url, {"page": 999}).status_code == 200

    # Country filter: 3 Ghana profiles -> 2 pages, and every page link keeps ?country=Ghana.
    r3 = client.get(url, {"country": "Ghana"})
    assert r3.status_code == 200
    assert r3.context["page_obj"].paginator.num_pages == 2
    links = re.findall(r'href="([^"]+)"', r3.content.decode())
    page_links = [link for link in links if "page=" in link]
    assert page_links
    for link in page_links:
        query = parse_qs(urlsplit(unescape(link)).query)
        assert query["country"] == ["Ghana"]

    next_page = next(link for link in page_links if "page=2" in link)
    r4 = client.get(url + "?" + urlsplit(unescape(next_page)).query)
    assert r4.status_code == 200
    assert r4.context["page_obj"].number == 2
    assert [p.github_username for p in r4.context["profiles"]] == ["lbuser1"]

@pytest.mark.django_db
def test_llms_txt_endpoint(client):
    response = client.get("/llms.txt")
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/plain")
    assert b"# OpenToAll" in response.content
    assert b"/explore/" in response.content


# --------------------------------------------------------------------------- #
# robots.txt and sitemap.xml                                                  #
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
def test_robots_txt(client):
    resp = client.get("/robots.txt")
    assert resp.status_code == 200
    assert resp["Content-Type"].startswith("text/plain")
    body = resp.content.decode()
    assert "User-agent: *" in body
    assert "Disallow: /admin/" in body
    assert "Sitemap: http://testserver/sitemap.xml" in body


@pytest.mark.django_db
def test_sitemap_uses_request_host(client, settings):
    settings.ALLOWED_HOSTS = ["opentoall.test"]
    open_issue = Issue.objects.create(
        github_issue_id=1, title="Open", url="https://github.com/a/b/issues/1",
        repo_full_name="a/b", is_assigned=False,
    )
    assigned = Issue.objects.create(
        github_issue_id=2, title="Taken", url="https://github.com/a/b/issues/2",
        repo_full_name="a/b", is_assigned=True,
    )
    resp = client.get("/sitemap.xml", HTTP_HOST="opentoall.test")
    assert resp.status_code == 200
    body = resp.content.decode()
    # Absolute URLs come from the request host, not the django.contrib.sites table.
    assert "example.com" not in body
    for name in ("home", "about", "support", "explore", "leaderboard"):
        assert "http://opentoall.test" + reverse(name) in body
    assert "http://opentoall.test" + reverse("issue_detail", args=[open_issue.pk]) in body
    assert reverse("issue_detail", args=[assigned.pk]) not in body


@pytest.mark.django_db
@pytest.mark.parametrize("htmx", [False, True])
def test_explore_foundation_filter(client, htmx):
    cache.clear()
    for i, foundation in enumerate(["CNCF", "CNCF", "Apache", ""]):
        Issue.objects.create(
            github_issue_id=500 + i, title=f"Found {i}", url="https://github.com/a/b",
            repo_full_name="a/b", foundation=foundation, stars_count=i,
        )
    headers = {"HTTP_HX_REQUEST": "true" if htmx else "false"}
    resp = client.get(reverse("explore"), {"foundation": "CNCF"}, **headers)
    assert resp.status_code == 200
    assert resp.context["total_count"] == 2
    assert {i.foundation for i in resp.context["page_obj"]} == {"CNCF"}
    assert resp.context["foundations"] == ["Apache", "CNCF"]
    if not htmx:
        html = resp.content.decode()
        assert 'name="foundation"' in html
        assert '<option value="CNCF" selected>' in html


@pytest.mark.django_db
def test_explore_foundation_filter_pagination(client):
    cache.clear()
    Issue.objects.bulk_create([
        Issue(
            github_issue_id=700 + i, title=f"CNCF {i}", url="https://github.com/a/b",
            repo_full_name="a/b", foundation="CNCF", stars_count=i,
        )
        for i in range(31)
    ])
    resp = client.get(reverse("explore"), {"foundation": "CNCF"})
    links = re.findall(r'(?:href|hx-get)="([^"]+)"', resp.content.decode())
    page_links = [link for link in links if "page=" in link]
    assert page_links
    for link in page_links:
        assert parse_qs(urlsplit(unescape(link)).query)["foundation"] == ["CNCF"]

        
        
@pytest.mark.django_db
@pytest.mark.parametrize("name", ["home", "about", "support", "explore", "leaderboard"])
def test_json_ld_on_main_pages(client, name):
    import json

    resp = client.get(reverse(name))
    assert resp.status_code == 200
    html = resp.content.decode()
    blocks = re.findall(
        r'<script type="application/ld\+json">(.*?)</script>', html, re.S
    )
    data = [json.loads(b) for b in blocks]  # every block must be valid JSON
    types = {d["@type"] for d in data}
    assert {"Organization", "WebSite", "WebPage"} <= types
    org = next(d for d in data if d["@type"] == "Organization")
    assert org["name"] == "OpenToAll"
    assert org["url"] == "http://testserver/"
    assert org["logo"].startswith("http://testserver/static/")
    page = next(d for d in data if d["@type"] == "WebPage")
    assert page["url"] == "http://testserver" + reverse(name)


# --------------------------------------------------------------------------- #
# Footer navigation (#54)                                                     #
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
def test_footer_covers_product_community_and_support(client, settings):
    settings.GITHUB_REPO_URL = "https://github.com/Ymax27/opentoall"
    resp = client.get(reverse("home"))
    assert resp.status_code == 200
    html = resp.content.decode()

    assert ">Produit<" in html
    assert ">Communauté<" in html
    assert ">Support<" in html

    assert reverse("about") in html
    assert reverse("support") in html
    assert "#faq" in html
    assert "https://github.com/Ymax27/opentoall/discussions" in html
    assert "CONTRIBUTING.md" in html
    assert "Built by" in html


# --------------------------------------------------------------------------- #
# Support (#45)                                                               #
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
def test_support_page_get(client):
    resp = client.get(reverse("support"))
    assert resp.status_code == 200
    assert b"Support" in resp.content
    assert b"sous quelques jours" in resp.content
    assert b"linxconcept27@gmail.com" in resp.content
    assert reverse("support").encode() in client.get(reverse("home")).content
    legacy = client.get("/contact/")
    assert legacy.status_code == 301
    assert legacy["Location"] == reverse("support")


@pytest.mark.django_db
def test_support_form_sends_email(client, settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    from django.core import mail

    resp = client.post(
        reverse("support"),
        {
            "name": "Amina",
            "email": "amina@example.com",
            "message": "Salut, question sur OpenToAll.",
            "website": "",
        },
    )
    assert resp.status_code == 302
    assert len(mail.outbox) == 1
    assert "Amina" in mail.outbox[0].subject
    assert mail.outbox[0].reply_to == ["amina@example.com"]
    assert "question sur OpenToAll" in mail.outbox[0].body


@pytest.mark.django_db
def test_support_form_honeypot_skips_email(client, settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    from django.core import mail

    resp = client.post(
        reverse("support"),
        {
            "name": "Bot",
            "email": "bot@example.com",
            "message": "spam",
            "website": "https://spam.example",
        },
    )
    assert resp.status_code == 302
    assert mail.outbox == []


@pytest.mark.django_db
def test_support_form_validation_errors(client):
    resp = client.post(
        reverse("support"),
        {"name": "", "email": "not-an-email", "message": "", "website": ""},
    )
    assert resp.status_code == 200
    assert resp.context["form"].errors


# --------------------------------------------------------------------------- #
# About / built-by credit (#44)                                               #
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
def test_about_page_and_built_by_credit(client):
    cache.clear()
    about = client.get(reverse("about"))
    assert about.status_code == 200
    assert "À propos".encode() in about.content
    assert b"Built by" in about.content
    assert b">Ymax<" in about.content
    assert b"12 amazing contributors" in about.content
    assert b"/graphs/contributors" in about.content

    home = client.get(reverse("home"))
    assert home.status_code == 200
    assert b"Built by" in home.content
    assert reverse("about").encode() in home.content


def test_get_repo_contributor_count_excludes_owner_bots_and_cursor(monkeypatch):
    class FakeResp:
        status_code = 200
        headers = {}

        def json(self):
            return [
                {"login": "dependabot[bot]", "type": "Bot"},
                {"login": "Ymax27", "type": "User"},
                {"login": "cursoragent", "type": "User"},
                {"login": None, "type": "Anonymous"},
                {"login": "alice", "type": "User"},
                {"login": "bob", "type": "User"},
            ]

    monkeypatch.setattr(
        "core.services.github_client.httpx.get",
        lambda *args, **kwargs: FakeResp(),
    )
    from core.services import github_client

    assert github_client.get_repo_contributor_count("Ymax27/opentoall") == 2


def test_get_repo_contributor_count_soft_fails(monkeypatch):
    import httpx
    from core.services import github_client

    def boom(*args, **kwargs):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr("core.services.github_client.httpx.get", boom)
    assert github_client.get_repo_contributor_count("a/b") is None



@pytest.mark.parametrize(
    "remaining, expected",
    [(0, 5.0), (9, 5.0), (10, 2.0), (49, 2.0), (50, 0.5), (99, 0.5), (100, 0.0), (5000, 0.0)],
)
def test_backoff_seconds_is_tiered(remaining, expected):
    from core.services import github_client

    assert github_client._backoff_seconds(remaining) == expected


def test_get_pauses_when_budget_is_low(monkeypatch):
    from core.services import github_client

    class FakeResp:
        status_code = 200
        headers = {"X-RateLimit-Remaining": "7"}
        text = ""

        def json(self):
            return {"ok": True}

    sleeps = []
    monkeypatch.setattr("core.services.github_client.httpx.get", lambda *a, **k: FakeResp())
    monkeypatch.setattr("core.services.github_client.time.sleep", sleeps.append)
    assert github_client._get("https://api.github.com/x", context="t") == {"ok": True}
    assert sleeps == [5.0]


def test_get_still_raises_on_rate_limit(monkeypatch):
    from core.services import github_client

    class Limited:
        status_code = 403
        headers = {"X-RateLimit-Remaining": "0"}
        text = "API rate limit exceeded"

    monkeypatch.setattr("core.services.github_client.httpx.get", lambda *a, **k: Limited())
    with pytest.raises(github_client.GitHubRateLimitError):
        github_client._get("https://api.github.com/x", context="t")


@pytest.fixture
def _no_ingest(monkeypatch):
    monkeypatch.setattr("core.tasks.ingest_issues", lambda **kw: 0)


@pytest.mark.django_db
def test_fetch_issues_header_token_accepted(client, settings, _no_ingest):
    settings.FETCH_ISSUES_TOKEN = "secret-token"
    settings.FETCH_ISSUES_ALLOW_QUERY_TOKEN = False
    resp = client.get(
        reverse("fetch_issues_trigger"), {"sync": "1"}, HTTP_X_FETCH_TOKEN="secret-token"
    )
    assert resp.status_code == 200


@pytest.mark.django_db
def test_fetch_issues_query_token_rejected_when_disabled(client, settings, _no_ingest):
    settings.FETCH_ISSUES_TOKEN = "secret-token"
    settings.FETCH_ISSUES_ALLOW_QUERY_TOKEN = False
    resp = client.get(reverse("fetch_issues_trigger"), {"token": "secret-token", "sync": "1"})
    assert resp.status_code == 403


@pytest.mark.django_db
def test_fetch_issues_query_token_warns_when_allowed(client, settings, _no_ingest, monkeypatch):
    settings.FETCH_ISSUES_TOKEN = "secret-token"
    settings.FETCH_ISSUES_ALLOW_QUERY_TOKEN = True
    warnings = []
    monkeypatch.setattr("core.views.logger.warning", lambda msg, *a, **k: warnings.append(msg))
    resp = client.get(reverse("fetch_issues_trigger"), {"token": "secret-token", "sync": "1"})
    assert resp.status_code == 200
    assert any("deprecated" in w for w in warnings)


@pytest.mark.django_db
def test_fetch_issues_non_ascii_token_is_403(client, settings):
    settings.FETCH_ISSUES_TOKEN = "secret-token"
    resp = client.get(reverse("fetch_issues_trigger"), HTTP_X_FETCH_TOKEN="s\u00e9c")
    assert resp.status_code == 403
