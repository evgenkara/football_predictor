def build_community_context(entry, thread):
    """Prepare canonical data and a target audience for future native drafting."""
    return {
        "canonical_event": {
            "event_key": entry.event_key,
            "occurred_at": entry.occurred_at,
            "category": entry.category,
            "title": entry.title,
            "description": entry.description,
            "model_version": entry.model_version,
            "importance": entry.importance,
            "visibility": entry.visibility,
            "source_type": entry.source_type,
            "source_ref": entry.source_ref,
        },
        "effective_language": thread.effective_language,
        "effective_style_profile": thread.effective_style_profile,
        "platform": {
            "slug": thread.platform.slug,
            "name": thread.platform.name,
            "base_url": thread.platform.base_url,
            "link_policy": thread.platform.link_policy,
        },
        "acquisition_code": thread.acquisition_code,
        "facts": entry.facts,
        "metrics": entry.metrics,
    }
