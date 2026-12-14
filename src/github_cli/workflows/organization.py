from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from website_cli.run_logging import logged_step, steps

from ..errors import fail
from ..models import OrganizationCreateResult
from ..site import Page
from .login import check_identity, protected

if TYPE_CHECKING:
    from ..api import GitHubClient


@logged_step("choose_free_plan")
async def choose_free(page: Page) -> None:
    import re

    snapshot = await page.snapshot()
    lines = snapshot.text.splitlines()
    choices = []
    for index, line in enumerate(lines):
        if not re.search(
            r'link "(?:Create a free organization|Join for free|Choose Free|Create organization for free)"',
            line,
            re.I,
        ):
            continue
        following = lines[index + 1] if index + 1 < len(lines) else ""
        match = re.search(r'/url: "?([^"\s]+)', following)
        if match is None:
            continue
        target = urlsplit(match[1])
        origin = urlsplit(page.origin)
        if (target.netloc and target.netloc != origin.netloc) or target.scheme not in (
            "",
            origin.scheme,
        ):
            continue
        if target.path in ("/account/organizations/new", "/organizations/new") and parse_qs(
            target.query
        ).get("plan") == ["free"]:
            for reference in snapshot.references:
                if re.search(r"\b" + re.escape(reference.ref) + r"\b", line):
                    choices.append(reference)
    if not choices:
        raise fail("UI_CHANGED", "A verified GitHub Free continuation was not found.")
    # Repeated card/comparison links have the same verified plan and destination.
    async with steps.action("select_plan", timeout=page.timeout, expected="GitHub Free"):
        await page.browser.click(choices[0])


def is_free_signup(url: str, site_origin: str) -> bool:
    current = urlsplit(url)
    origin = urlsplit(site_origin)
    return (
        (current.scheme, current.netloc) == (origin.scheme, origin.netloc)
        and current.path in ("/account/organizations/new", "/organizations/new")
        and parse_qs(current.query).get("plan") == ["free"]
    )


@logged_step("form", section=True)
async def create_organization(
    page: Page, client: "GitHubClient", namespace: str, email: str
) -> OrganizationCreateResult:
    state = await page.state()
    if is_free_signup(str(state.get("url", "")), page.origin):
        # Returning to the plans page would discard a just-completed human verification.
        check_identity(state, client.username, required=True)
        draft = await page.evaluate(
            """document.querySelector('input[name="organization[login]"], input#organization_login')?.value"""
        )
        if draft and str(draft).casefold() != namespace.casefold():
            raise fail("INVALID_INPUT", "A different organization is being edited in this browser.")
    else:
        await page.navigate("/organizations/plan")
        await protected(page, client)
        await choose_free(page)
    await protected(page, client)
    await page.fill(r'textbox "(Organization name|Organization account name)(?: \*)?"', namespace)
    await page.fill(r'textbox "(Contact email|Contact email address|Email)(?: \*)?"', email)
    state = await page.state()
    if state.get("conflict"):
        raise fail("NAME_CONFLICT", "Organization namespace is unavailable; choose another name.")
    await page.click(r'radio "(My personal account|My personal account.*)"', optional=True)
    # Required terms may be a checkbox; optional mail/member controls are left alone.
    snapshot = await page.snapshot()
    for line in snapshot.text.splitlines():
        if (
            "checkbox" in line
            and "[checked]" not in line
            and any(word in line.casefold() for word in ("terms", "agree to", "accept the"))
        ):
            import re

            label = re.search(r'checkbox "([^"]+)"', line)
            if label:
                await page.click(r'checkbox "' + re.escape(label[1]) + '"')
    # Confirm the Free form and exact target before the one permitted submit.
    form = await page.evaluate(r"""(() => ({
       free: (/free/i.test(document.body.innerText) || new URL(location.href).searchParams.get('plan') === 'free') &&
         !/\$\s*[1-9]/.test(document.querySelector('form')?.innerText || ''),
       name: document.querySelector('input[name="organization[login]"], input#organization_login')?.value,
       email: document.querySelector('input[name="organization[billing_email]"], input#organization_billing_email')?.value
    }))()""")
    check_identity(await page.state(), client.username, required=True)
    if not form.get("free") or form.get("name") != namespace or form.get("email") != email:
        raise fail(
            "UI_CHANGED", "Organization form does not confirm the requested Free plan and target."
        )
    try:
        steps.event("submission.attempted", replay="reconcile_first")
        await page.click(r'button "(Create organization|Create your organization|Next)"')
        state = await page.wait(
            lambda s: bool(s.get("conflict")) or "/organizations/new" not in str(s.get("url", ""))
        )
        if state.get("conflict"):
            raise fail(
                "NAME_CONFLICT", "Organization namespace is unavailable; choose another name."
            )
        await page.click(
            r'(link|button) "(Skip this step|Skip|Complete setup|Finish)"', optional=True
        )
        # Reconciliation reads only the requested namespace and current visible actor.
        await page.navigate("/" + namespace)
        state = await page.state()
        check_identity(state, client.username, required=True)
        path = urlsplit(str(state["url"])).path.rstrip("/")
        if path.casefold() != "/" + namespace.casefold() or not state.get("orgCreated"):
            raise fail(
                "OUTCOME_UNKNOWN",
                "Organization creation cannot be confirmed; inspect the browser.",
                unknown=True,
            )
    except BaseException as error:
        import asyncio

        from website_cli.errors import OperationError

        if isinstance(error, asyncio.CancelledError | OperationError):
            raise
        raise fail(
            "OUTCOME_UNKNOWN",
            "Organization submission may have succeeded; inspect its namespace before retrying.",
            unknown=True,
        ) from None
    return OrganizationCreateResult(namespace, page.origin + "/" + namespace, client.username)
