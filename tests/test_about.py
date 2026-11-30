from brackfast_orders import about


def test_every_library_has_a_license_text():
	for lib in about.LIBRARIES:
		assert lib.texts(), lib.name


def test_third_party_text():
	text = about.third_party_text()
	assert text.startswith(about.title())
	for lib in about.LIBRARIES:
		assert f"\n{lib.name}" in text
	assert "SIL OPEN FONT LICENSE" in text and "Apache License" in text
