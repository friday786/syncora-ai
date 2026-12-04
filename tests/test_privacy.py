from syncora_ai.privacy import Pseudonymizer


def test_masks_pii_and_reveals_back():
    p = Pseudonymizer()
    rows = p.mask_rows([
        {"PatientName": "Ahmed Khan", "MrNumber": "SPH-0002", "DoctorName": "Dr Ali", "Cnic": "35202-1234567-1"},
        {"PatientName": "Ahmed Khan", "MrNumber": "SPH-0002", "DoctorName": "Dr Sara"},
    ])
    assert rows[0]["PatientName"] == "PATIENT_1" and rows[1]["PatientName"] == "PATIENT_1"
    assert rows[0]["MrNumber"] == "MR_1" and rows[0]["Cnic"] == "CNIC_1"
    assert rows[0]["DoctorName"] == "Dr Ali"  # doctors are not patient PII
    assert p.reveal("PATIENT_1 (MR_1) has a visit") == "Ahmed Khan (SPH-0002) has a visit"


def test_token_10_is_not_confused_with_token_1():
    p = Pseudonymizer()
    for i in range(1, 11):
        p.token_for("PATIENT", f"Name {i}")
    assert p.reveal("PATIENT_10 and PATIENT_1") == "Name 10 and Name 1"


def test_reveal_args_restores_sql_literals():
    p = Pseudonymizer()
    p.token_for("MR", "SPH-0009")
    assert p.reveal_args({"sql": "SELECT * FROM vw_OpdVisits WHERE MrNumber = 'MR_1'"})["sql"].endswith("'SPH-0009'")


def test_disabled_passes_through():
    p = Pseudonymizer(enabled=False)
    assert p.mask_row({"PatientName": "X"}) == {"PatientName": "X"}
