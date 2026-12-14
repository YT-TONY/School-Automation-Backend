# app/services/pdf_service.py

import io
import os
import httpx
from datetime import datetime
from typing import Optional, List, Dict, Any
from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable, Image as RLImage
)
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_LEFT


class PDFGeneratorService:

    @staticmethod
    def _fetch_image_flowable(url: Optional[str], width: float, height: float) -> Optional[RLImage]:
        """Safely fetches a remote CDN image or local file path and converts it to a ReportLab Flowable."""
        if not url:
            return None
        try:
            if url.startswith("http://") or url.startswith("https://"):
                with httpx.Client(timeout=5.0) as client:
                    res = client.get(url)
                    if res.status_code == 200:
                        img_data = io.BytesIO(res.content)
                        return RLImage(img_data, width=width, height=height)
            else:
                local_path = url.lstrip("/") if url.startswith("/") and not os.path.exists(url) else url
                if os.path.exists(local_path):
                    return RLImage(local_path, width=width, height=height)
        except Exception as e:
            print(f"[PDF Engine Warning]: Unable to render image from {url}: {str(e)}")
        return None

    @classmethod
    def generate_payment_receipt_pdf(
        cls,
        school_name: str,
        receipt_number: str,
        reference: str,
        payer_name: str,
        payer_email: str,
        amount_total: float,
        amount_school: float,
        platform_fee: float,
        payment_type: str,
        channel: str,
        created_at: datetime,
        branding: Dict[str, Any],
        branch_location: Optional[str] = None,
        branch_phone: Optional[str] = None,
    ) -> bytes:
        buffer = io.BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=letter,
            rightMargin=36,
            leftMargin=36,
            topMargin=36,
            bottomMargin=36,
        )

        styles = getSampleStyleSheet()
        primary_hex = branding.get("primary_color", "#1E3A8A")
        secondary_hex = branding.get("secondary_color", "#F59E0B")

        primary_color = colors.HexColor(primary_hex)
        secondary_color = colors.HexColor(secondary_hex)

        title_style = ParagraphStyle(
            'SchoolTitle', parent=styles['Heading1'], fontName='Helvetica-Bold', fontSize=18, leading=22, textColor=primary_color, alignment=TA_LEFT
        )
        location_style = ParagraphStyle(
            'BranchLocation', parent=styles['Normal'], fontName='Helvetica', fontSize=8.5, leading=11, textColor=colors.HexColor("#475569"), alignment=TA_LEFT
        )
        subtitle_style = ParagraphStyle(
            'ReceiptSub', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=12, leading=15, textColor=secondary_color, alignment=TA_LEFT
        )
        meta_style = ParagraphStyle('MetaText', parent=styles['Normal'], fontName='Helvetica', fontSize=9, leading=13, textColor=colors.HexColor("#334155"))
        meta_bold = ParagraphStyle('MetaBold', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=10, leading=14, textColor=colors.HexColor("#0F172A"))

        elements = []

        # Logo & School/Branch Branding Header
        logo_url = branding.get("logo_url")
        logo_flowable = cls._fetch_image_flowable(logo_url, width=60, height=60)

        resolved_location = branch_location or branding.get("branch_location")
        resolved_phone = branch_phone or branding.get("branch_phone")

        header_text_block = [Paragraph(school_name.upper(), title_style)]
        if resolved_location or resolved_phone:
            contact_line = " | ".join([p for p in [resolved_location, resolved_phone] if p])
            header_text_block.append(Paragraph(contact_line, location_style))
        header_text_block.extend([
            Spacer(1, 3),
            Paragraph("OFFICIAL PAYMENT RECEIPT", subtitle_style),
        ])

        if logo_flowable:
            header_table = Table([[logo_flowable, header_text_block]], colWidths=[70, 470])
            header_table.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE')]))
            elements.append(header_table)
        else:
            elements.extend(header_text_block)

        elements.append(Spacer(1, 10))
        elements.append(HRFlowable(width="100%", thickness=1.5, color=primary_color, spaceAfter=15))

        # Receipt Metadata Grid
        meta_data = [
            [
                Paragraph("<b>Receipt No:</b> " + receipt_number, meta_style),
                Paragraph("<b>Date:</b> " + created_at.strftime("%d %b, %Y %I:%M %p"), meta_style),
            ],
            [
                Paragraph("<b>Transaction Ref:</b> " + reference, meta_style),
                Paragraph("<b>Payment Channel:</b> " + (channel or "Online Card/Transfer").upper(), meta_style),
            ],
            [
                Paragraph("<b>Payer Name:</b> " + payer_name, meta_style),
                Paragraph("<b>Payer Email:</b> " + payer_email, meta_style),
            ],
        ]
        meta_table = Table(meta_data, colWidths=[270, 270])
        meta_table.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
        ]))
        elements.append(meta_table)
        elements.append(Spacer(1, 15))

        # Item Summary Table
        table_data = [
            [
                Paragraph("<b>Item Description</b>", meta_bold),
                Paragraph("<b>Type</b>", meta_bold),
                Paragraph("<b>Amount (NGN)</b>", meta_bold),
            ],
            [
                Paragraph(f"School Fee / Service Payment ({payment_type})", meta_style),
                Paragraph(payment_type, meta_style),
                Paragraph(f"₦{amount_school:,.2f}", meta_style),
            ],
            [
                Paragraph("Platform Gateway & Processing Fee", meta_style),
                Paragraph("PROCESSING", meta_style),
                Paragraph(f"₦{platform_fee:,.2f}", meta_style),
            ],
            [
                Paragraph("<b>TOTAL AMOUNT PAID</b>", meta_bold),
                Paragraph("", meta_style),
                Paragraph(f"<b>₦{amount_total:,.2f}</b>", meta_bold),
            ],
        ]

        summary_table = Table(table_data, colWidths=[260, 140, 140])
        summary_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#F1F5F9")),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.HexColor("#0F172A")),
            ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
            ('ALIGN', (2, 0), (2, -1), 'RIGHT'),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
            ('TOPPADDING', (0, 0), (-1, -1), 8),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor("#E2E8F0")),
        ]))
        elements.append(summary_table)
        elements.append(Spacer(1, 30))

        # Footer Notice
        footer_style = ParagraphStyle('FooterNotice', parent=styles['Normal'], fontName='Helvetica-Oblique', fontSize=8, textColor=colors.HexColor("#64748B"), alignment=TA_CENTER)
        elements.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#CBD5E1"), spaceAfter=10))
        elements.append(Paragraph("This is an officially generated electronic receipt. Valid without a physical signature.", footer_style))

        doc.build(elements)
        buffer.seek(0)
        return buffer.getvalue()

    @classmethod
    def generate_result_sheet_pdf(
        cls,
        school_name: str,
        student_name: str,
        admission_number: str,
        class_name: str,
        session: str,
        term: str,
        results: List[Dict[str, Any]],
        branding: Dict[str, Any],
        student_photo_url: Optional[str] = None,
        branch_location: Optional[str] = None,
        branch_phone: Optional[str] = None,
    ) -> bytes:
        buffer = io.BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=letter,
            rightMargin=36,
            leftMargin=36,
            topMargin=36,
            bottomMargin=36,
        )

        styles = getSampleStyleSheet()
        primary_hex = branding.get("primary_color", "#1E3A8A")
        secondary_hex = branding.get("secondary_color", "#F59E0B")

        primary_color = colors.HexColor(primary_hex)
        secondary_color = colors.HexColor(secondary_hex)

        title_style = ParagraphStyle('SchoolTitle', parent=styles['Heading1'], fontName='Helvetica-Bold', fontSize=18, leading=22, textColor=primary_color, alignment=TA_CENTER)
        location_style = ParagraphStyle('CampusLocation', parent=styles['Normal'], fontName='Helvetica', fontSize=8.5, leading=11, alignment=TA_CENTER, textColor=colors.HexColor("#475569"))
        subtitle_style = ParagraphStyle('ResultSub', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=11, leading=14, textColor=secondary_color, alignment=TA_CENTER)
        cell_style = ParagraphStyle('Cell', parent=styles['Normal'], fontName='Helvetica', fontSize=9, leading=12)
        cell_bold = ParagraphStyle('CellB', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=9, leading=12)

        elements = []

        # 1. School & Branch Header Block with Logo
        logo_flowable = cls._fetch_image_flowable(branding.get("logo_url"), width=55, height=55)

        resolved_location = branch_location or branding.get("branch_location")
        resolved_phone = branch_phone or branding.get("branch_phone")

        header_text = [Paragraph(school_name.upper(), title_style)]
        if resolved_location or resolved_phone:
            contact_line = " | ".join([p for p in [resolved_location, resolved_phone] if p])
            header_text.append(Paragraph(contact_line, location_style))

        header_text.extend([
            Paragraph(f'"{branding.get("motto", "Excellence & Knowledge")}"', ParagraphStyle('Motto', parent=styles['Normal'], fontName='Helvetica-Oblique', fontSize=8, alignment=TA_CENTER, textColor=colors.HexColor("#64748B"))),
            Spacer(1, 3),
            Paragraph(f"OFFICIAL STUDENT REPORT CARD ({session.upper()} - {term.upper()})", subtitle_style),
        ])

        if logo_flowable:
            head_table = Table([[logo_flowable, header_text]], colWidths=[65, 475])
            head_table.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE')]))
            elements.append(head_table)
        else:
            elements.extend(header_text)

        elements.append(Spacer(1, 8))
        elements.append(HRFlowable(width="100%", thickness=1.5, color=primary_color, spaceAfter=12))

        # 2. Student Info Profile + Passport Photo Block
        photo_flowable = cls._fetch_image_flowable(student_photo_url, width=60, height=60)

        student_info_rows = [
            [Paragraph(f"<b>Student Name:</b> {student_name}", cell_style), Paragraph(f"<b>Admission No:</b> {admission_number}", cell_style)],
            [Paragraph(f"<b>Class:</b> {class_name}", cell_style), Paragraph(f"<b>Session / Term:</b> {session} ({term})", cell_style)],
        ]
        info_table = Table(student_info_rows, colWidths=[240, 230])
        info_table.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('BOTTOMPADDING', (0, 0), (-1, -1), 4)]))

        if photo_flowable:
            profile_grid = Table([[info_table, photo_flowable]], colWidths=[470, 70])
            profile_grid.setStyle(TableStyle([
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('ALIGN', (1, 0), (1, 0), 'RIGHT'),
            ]))
            elements.append(profile_grid)
        else:
            elements.append(info_table)

        elements.append(Spacer(1, 12))

        # 3. Academic Scores Table
        headers = [
            Paragraph("<b>Subject Name</b>", cell_bold),
            Paragraph("<b>CA (40)</b>", cell_bold),
            Paragraph("<b>Exam (60)</b>", cell_bold),
            Paragraph("<b>Total (100)</b>", cell_bold),
            Paragraph("<b>Grade</b>", cell_bold),
        ]
        table_rows = [headers]

        total_accumulated = 0.0
        for r in results:
            ca = float(r.get("ca", 0.0) or 0.0)
            exam = float(r.get("exam", 0.0) or 0.0)
            total = float(r.get("total", 0.0) or (ca + exam))
            total_accumulated += total

            table_rows.append([
                Paragraph(r.get("subject", "Subject"), cell_style),
                Paragraph(f"{ca:.1f}", cell_style),
                Paragraph(f"{exam:.1f}", cell_style),
                Paragraph(f"{total:.1f}%", cell_bold),
                Paragraph(r.get("grade", "N/A"), cell_bold),
            ])

        avg_score = total_accumulated / len(results) if results else 0.0

        # Summary Row
        table_rows.append([
            Paragraph("<b>SUMMARY OVERVIEW</b>", cell_bold),
            Paragraph("", cell_style),
            Paragraph("", cell_style),
            Paragraph(f"<b>Avg: {avg_score:.1f}%</b>", cell_bold),
            Paragraph(f"<b>Total: {total_accumulated:.1f}</b>", cell_bold),
        ])

        results_table = Table(table_rows, colWidths=[200, 80, 80, 90, 90])
        results_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#F1F5F9")),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor("#E2E8F0")),
        ]))
        elements.append(results_table)
        elements.append(Spacer(1, 20))

        # 4. Footer
        footer_style = ParagraphStyle('FooterNotice', parent=styles['Normal'], fontName='Helvetica-Oblique', fontSize=8, textColor=colors.HexColor("#64748B"), alignment=TA_CENTER)
        elements.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#CBD5E1"), spaceAfter=8))
        elements.append(Paragraph("This result card is verified & published via the Multi-Tenant School Automation Platform. Official without physical alteration.", footer_style))

        doc.build(elements)
        buffer.seek(0)
        return buffer.getvalue()