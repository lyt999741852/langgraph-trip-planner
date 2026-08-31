from app.rag.pipeline import RAGPipelinePlan


def test_rag_plan_is_configuration_first_and_has_parent_child_chunks():
    plan = RAGPipelinePlan()
    manifest = plan.manifest(
        title="授权测试攻略",
        content="北京旅行建议。" * 300,
        source_name="test",
        license_note="test-only",
    )

    chunks = plan.preview(manifest, "北京旅行建议。" * 300)
    config = plan.public_config()

    assert manifest.status == "draft"
    assert chunks
    assert all(chunk.parent_id for chunk in chunks)
    assert config["embedding"]["provider"] == "bge"
    assert config["rerank"]["provider"] == "cross_encoder"
    assert config["embedding"]["configured"] is False
