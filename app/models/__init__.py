# app/models/__init__.py

from app.core.database import Base
from app.models.school import School, SchoolGroup, SchoolType
from app.models.user import User, UserRole
from app.models.academic import ClassArm, Subject
from app.models.student import Student, StudentStatus
from app.models.result import Result, ResultStatus
from app.models.pin import ResultPin
from app.models.teacher_assignment import TeacherAssignment
from app.models.fee import FeeItem, FeeType, StudentFeeSelection
from app.models.invoice import Invoice, InvoiceStatus
from app.models.parent import ParentStudentLink
from app.models.remark import TerminalRemark
from app.models.audit import ResultStatusAudit
from app.models.psychomotor import AffectivePsychomotorDomain
from app.models.hostel import Hostel, HostelRoom, BedAllocation, ReservationStatus
from app.models.grading import GradingScale
from app.models.payment import PaymentTransaction, PaymentReceipt, PaymentStatus, PaymentType
from app.models.onboarding_job import (
    OnboardingJob,
    OnboardingJobRecipient,
    OnboardingJobStatus,
    OnboardingHandoffStatus,
    OnboardingRecipientStatus,
)
from app.models.admission import AdmissionAppointment

__all__ = [
    "Base",
    "School",
    "SchoolGroup",
    "SchoolType",
    "User",
    "UserRole",
    "ClassArm",
    "Subject",
    "Student",
    "StudentStatus",
    "Result",
    "ResultStatus",
    "ResultPin",
    "TeacherAssignment",
    "FeeItem",
    "FeeType",
    "StudentFeeSelection",
    "Invoice",
    "InvoiceStatus",
    "ParentStudentLink",
    "TerminalRemark",
    "ResultStatusAudit",
    "AffectivePsychomotorDomain",
    "Hostel",
    "HostelRoom",
    "BedAllocation",
    "ReservationStatus",
    "GradingScale",
    "PaymentTransaction",
    "PaymentReceipt",
    "PaymentStatus",
    "PaymentType",
    "OnboardingJob",
    "OnboardingJobRecipient",
    "OnboardingJobStatus",
    "OnboardingHandoffStatus",
    "OnboardingRecipientStatus",
    "AdmissionAppointment",
]