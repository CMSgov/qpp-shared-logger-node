"""Changelog builder module for generating changelog content from categorized PRs."""


class ChangeRenderer:
    """Renders individual PRs using a template."""

    def __init__(self, template: str):
        self.template = template

    def render(self, pr: dict) -> str:
        return (
            self.template.replace("$TITLE", pr["title"])
            .replace("$AUTHOR", pr["user"]["login"])
            .replace("$NUMBER", str(pr["number"]))
        )


class ChangelogBuilder:
    """Builds changelog from categorized PRs."""

    def __init__(self, categories: list[dict], change_template: str):
        self.categories = categories
        self.renderer = ChangeRenderer(change_template)
        self.all_category_labels = set()
        for cat in categories:
            self.all_category_labels.update(cat["labels"])

    def build(self, prs: list[dict]) -> str:
        if not prs:
            return "* No changes"

        sections = []
        for cat in self.categories:
            matching = [
                pr
                for pr in prs
                if any(label["name"] in cat["labels"] for label in pr["labels"])
            ]
            if matching:
                entries = "\n".join(self.renderer.render(pr) for pr in matching)
                sections.append(f"## {cat['title']}\n{entries}")

        uncategorized = [
            pr
            for pr in prs
            if not any(label["name"] in self.all_category_labels for label in pr["labels"])
        ]
        if uncategorized:
            entries = "\n".join(self.renderer.render(pr) for pr in uncategorized)
            sections.append(f"## Other Changes\n{entries}")

        return "\n\n".join(sections) if sections else "* No changes"